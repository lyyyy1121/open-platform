"""Fail-closed in-memory GuardrailEngine supporting safe CEL predicates and callable policies."""

from __future__ import annotations

import ast
import importlib
import re
from typing import Any

from .types import CompiledPolicy, PolicyDecision

_STRICTNESS_ORDER = {
    "allow": 0,
    "redirect": 1,
    "invoke_action": 2,
    "llm_self_examine": 3,
    "ask": 4,
    "deny": 5,
}

# Normalize CEL logical/method syntax to Python AST subset (non-Turing-complete, zero `eval`)
_CEL_HAS_RE = re.compile(r"\bhas\(\s*([a-zA-Z_][a-zA-Z0-9_.]*)\s*\)")


def evaluate_cel_subset(expr: str, env: dict[str, Any]) -> bool:
    """Safely evaluate a side-effect-free CEL boolean expression over `env` using `ast` walking."""
    py_expr = expr
    py_expr = _CEL_HAS_RE.sub(lambda m: f"_has({m.group(1)!r})", py_expr)
    py_expr = py_expr.replace("&&", " and ").replace("||", " or ")
    py_expr = re.sub(r"(?<![=!<>])!(?!=)", " not ", py_expr)
    py_expr = py_expr.replace("true", "True").replace("false", "False").replace("null", "None")
    tree = ast.parse(py_expr, mode="eval")
    return bool(_eval_ast_node(tree.body, env))


def _resolve_dotted_from_env(dotted: str, env: dict[str, Any]) -> tuple[bool, Any]:
    cur: Any = env
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _eval_ast_node(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.Attribute):
        target = _eval_ast_node(node.value, env)
        if isinstance(target, dict):
            return target.get(node.attr)
        return None
    if isinstance(node, ast.Subscript):
        target = _eval_ast_node(node.value, env)
        key = _eval_ast_node(node.slice, env)
        if isinstance(target, (dict, list, tuple)):
            try:
                return target[key]
            except (KeyError, IndexError, TypeError):
                return None
        return None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not bool(_eval_ast_node(node.operand, env))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_eval_ast_node(node.operand, env)
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return all(bool(_eval_ast_node(v, env)) for v in node.values)
        if isinstance(node.op, ast.Or):
            return any(bool(_eval_ast_node(v, env)) for v in node.values)
    if isinstance(node, ast.Compare):
        left = _eval_ast_node(node.left, env)
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval_ast_node(comparator, env)
            if left is None or right is None:
                if isinstance(op, ast.Eq):
                    ok = left == right
                elif isinstance(op, ast.NotEq):
                    ok = left != right
                else:
                    return False
            elif isinstance(op, ast.Eq):
                ok = left == right
            elif isinstance(op, ast.NotEq):
                ok = left != right
            elif isinstance(op, ast.Gt):
                ok = left > right
            elif isinstance(op, ast.GtE):
                ok = left >= right
            elif isinstance(op, ast.Lt):
                ok = left < right
            elif isinstance(op, ast.LtE):
                ok = left <= right
            elif isinstance(op, ast.In):
                ok = left in right
            elif isinstance(op, ast.NotIn):
                ok = left not in right
            else:
                raise ValueError(f"Unsupported comparison operator: {type(op).__name__}")
            if not ok:
                return False
            left = right
        return True
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "_has" and len(node.args) == 1:
            path_arg = _eval_ast_node(node.args[0], env)
            exists, _ = _resolve_dotted_from_env(str(path_arg), env)
            return exists
        if isinstance(node.func, ast.Name) and node.func.id == "size" and len(node.args) == 1:
            val = _eval_ast_node(node.args[0], env)
            return len(val) if isinstance(val, (str, list, dict, tuple)) else 0
        if isinstance(node.func, ast.Attribute):
            receiver = _eval_ast_node(node.func.value, env)
            arg_vals = [_eval_ast_node(a, env) for a in node.args]
            if isinstance(receiver, str) and len(arg_vals) == 1 and isinstance(arg_vals[0], str):
                if node.func.attr == "contains":
                    return arg_vals[0] in receiver
                if node.func.attr == "startsWith":
                    return receiver.startswith(arg_vals[0])
                if node.func.attr == "endsWith":
                    return receiver.endswith(arg_vals[0])
                if node.func.attr == "matches":
                    return bool(re.search(arg_vals[0], receiver))
        raise ValueError("Disallowed function call in CEL predicate")
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_ast_node(el, env) for el in node.elts]
    raise ValueError(f"Unsupported syntax in CEL predicate: {type(node).__name__}")


# Normalize common vendor-native shell/file tool names so portable policies match across harnesses
_CANONICAL_TOOL_ALIASES: dict[str, tuple[str, ...]] = {
    "shell": ("shell", "Bash", "bash", "pwsh", "exec_command"),
    "Bash": ("Bash", "bash", "shell", "exec_command"),
    "bash": ("bash", "Bash", "shell", "exec_command"),
}


class GuardrailEngine:
    """Stateful session policy engine with fail-closed semantics on `request` and `tool_call`."""

    def __init__(self, policies: tuple[CompiledPolicy, ...], labels_schema: dict[str, dict[str, Any]]) -> None:
        self._policies = policies
        self._labels_schema = labels_schema
        self.labels: dict[str, str] = {
            k: str(v["initial"])
            for k, v in labels_schema.items()
            if isinstance(v, dict) and v.get("initial") is not None
        }
        self.state: dict[str, Any] = {}

    def _matches_trigger(self, triggers: tuple[str, ...], phase: str, tool_name: str | None) -> bool:
        if not triggers:
            return True
        for trig in triggers:
            if ":" in trig:
                t_phase, t_tool = trig.split(":", 1)
                if t_phase != phase or tool_name is None:
                    continue
                aliases = _CANONICAL_TOOL_ALIASES.get(t_tool, (t_tool,))
                stripped = tool_name.split("__")[-1] if tool_name.startswith("mcp__") else tool_name
                if tool_name in aliases or stripped in aliases:
                    return True
            elif trig == phase:
                return True
        return False

    def _matches_condition(self, condition: dict[str, list[str]]) -> bool:
        for key, allowed in condition.items():
            if self.labels.get(key) not in allowed:
                return False
        return True

    def evaluate(
        self,
        phase: str,
        *,
        tool_name: str | None = None,
        args: dict[str, Any] | None = None,
        result: Any = None,
        text: str = "",
    ) -> PolicyDecision:
        best = PolicyDecision(action="allow")
        merged_args = dict(args or {})
        args_mutated = False

        env = {
            "phase": phase,
            "tool_name": tool_name or "",
            "args": merged_args,
            "result": result,
            "text": text,
            "labels": dict(self.labels),
            "state": dict(self.state),
        }

        for pol in self._policies:
            if not self._matches_trigger(pol.triggers, phase, tool_name):
                continue
            if not self._matches_condition(pol.condition):
                continue

            try:
                fired = False
                decision: PolicyDecision | None = None

                if pol.cel_expr is not None:
                    fired = evaluate_cel_subset(pol.cel_expr, env)
                    if not fired:
                        continue
                    if pol.policy_type == "rule":
                        decision = PolicyDecision(
                            action=pol.enforce_action,
                            reason=pol.enforce_reason or f"Triggered rule `{pol.name}`",
                            updated_args=dict(pol.enforce_params) if pol.enforce_action == "redirect" else None,
                            policy_name=pol.name,
                        )

                if pol.policy_type == "function" and pol.function_path:
                    decision = self._invoke_callable(pol, env)
                elif pol.policy_type == "prompt":
                    # Deterministic pass unless external judge client overrides
                    decision = PolicyDecision(action="allow", policy_name=pol.name)

                if decision is None:
                    continue

                if decision.action == "redirect" and decision.updated_args:
                    merged_args.update(decision.updated_args)
                    env["args"] = merged_args
                    args_mutated = True

                for lk, lv in decision.label_updates.items():
                    if not pol.set_labels or lk in pol.set_labels:
                        allowed_vals = (self._labels_schema.get(lk) or {}).get("values")
                        if allowed_vals is None or lv in allowed_vals:
                            self.labels[lk] = lv

                if _STRICTNESS_ORDER.get(decision.action, 0) > _STRICTNESS_ORDER.get(best.action, 0):
                    best = decision
            except Exception as exc:
                # Fail-closed on `request` and `tool_call`; fail-open with log on post-facto `tool_result`
                if phase in ("request", "tool_call"):
                    return PolicyDecision(
                        action="deny",
                        reason=f"Fail-closed: policy `{pol.name}` raised {type(exc).__name__}: {exc}",
                        policy_name=pol.name,
                    )

        if args_mutated and best.action in ("allow", "redirect"):
            return PolicyDecision(
                action="redirect",
                reason=best.reason,
                updated_args=merged_args,
                policy_name=best.policy_name,
            )
        return best

    def _invoke_callable(self, pol: CompiledPolicy, env: dict[str, Any]) -> PolicyDecision:
        mod_name, _, attr = pol.function_path.rpartition(".")  # type: ignore[union-attr]
        mod = importlib.import_module(mod_name)
        target = getattr(mod, attr)
        evaluator = target(**pol.function_args) if pol.function_args else target
        out = evaluator(env, self.state)
        if isinstance(out, PolicyDecision):
            return out
        if isinstance(out, dict):
            return PolicyDecision(
                action=str(out.get("action", "allow")).lower(),
                reason=str(out.get("reason", "")),
                updated_args=out.get("updated_args"),
                label_updates=dict(out.get("label_updates") or {}),
                policy_name=pol.name,
            )
        return PolicyDecision(action="allow", policy_name=pol.name)
