"""Fail-closed in-memory GuardrailEngine supporting safe CEL predicates and callable policies."""

from __future__ import annotations

import ast
import copy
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
    # Translate syntax outside quoted literals only ("true", URLs, regexes stay intact).
    parts = re.split(r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')", expr)
    for i in range(0, len(parts), 2):
        part = parts[i].replace("&&", " and ").replace("||", " or ")
        part = re.sub(r"(?<![=!<>])!(?!=)", " not ", part)
        part = re.sub(r"\b(true|false|null)\b", lambda m: {"true": "True", "false": "False", "null": "None"}[m[0]], part)
        parts[i] = _CEL_HAS_RE.sub(lambda m: f"_has({m.group(1)!r})", part)
    tree = ast.parse("".join(parts).strip(), mode="eval")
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

    def __init__(self, policies: tuple[CompiledPolicy, ...], labels_schema: dict[str, dict[str, Any]], *, mock_execution: bool = False) -> None:
        self._mock_execution = mock_execution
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
        original = copy.deepcopy(args or {})
        merged_args = copy.deepcopy(original)
        env = {"phase": phase, "tool_name": tool_name or "", "args": merged_args,
               "result": result, "text": text, "labels": dict(self.labels), "state": copy.deepcopy(self.state)}
        active = [p for p in self._policies if self._matches_trigger(p.triggers, phase, tool_name)
                  and self._matches_condition(p.condition)]
        best = PolicyDecision(action="allow")
        state_before = copy.deepcopy(self.state)
        pending_labels: dict[str, str] = {}
        try:
            # Only declarative redirects normalize arguments. Callables are evaluated
            # once, after normalization, so stateful checks are never replayed.
            redirects = [p for p in active if p.policy_type == "rule" and p.enforce_action == "redirect"]
            if redirects and phase != "tool_call":
                raise ValueError("redirect is supported only before tool execution")
            for _ in range(16):
                changed = False
                for pol in redirects:
                    if pol.cel_expr and evaluate_cel_subset(pol.cel_expr, env):
                        before = copy.deepcopy(merged_args)
                        merged_args.update(copy.deepcopy(pol.enforce_params))
                        changed = changed or merged_args != before
                if not changed:
                    break
            else:
                raise ValueError("redirect rules did not converge")

            for pol in active:
                if pol in redirects:
                    continue
                if pol.policy_type == "prompt":
                    raise ValueError("prompt judge is not configured")
                fired = pol.cel_expr is None or evaluate_cel_subset(pol.cel_expr, env)
                # A redirect must never turn an original deny/ask into a permit.
                if pol.policy_type == "rule" and pol.enforce_action in ("deny", "ask") and pol.cel_expr:
                    fired = fired or evaluate_cel_subset(pol.cel_expr, {**env, "args": original})
                if not fired:
                    continue
                if pol.policy_type == "function":
                    if self._mock_execution:
                        raise ValueError("callable policy is not executed in mock mode")
                    decision = self._invoke_callable(pol, copy.deepcopy(env))
                    if decision.action == "redirect":
                        raise ValueError("callable redirects are unsupported; use declarative redirect rules")
                else:
                    decision = PolicyDecision(action=pol.enforce_action, reason=pol.enforce_reason,
                                              policy_name=pol.name)
                if decision.action not in ("allow", "deny", "ask"):
                    raise ValueError("unsupported policy action")
                for key, value in decision.label_updates.items():
                    if key not in pol.set_labels or key not in self._labels_schema:
                        raise ValueError("undeclared label update")
                    values = self._labels_schema[key].get("values")
                    if values is not None and value not in values:
                        raise ValueError("invalid label value")
                    pending_labels[key] = value
                if _STRICTNESS_ORDER[decision.action] > _STRICTNESS_ORDER[best.action]:
                    best = decision
            if best.action in ("deny", "ask"):
                self.state = state_before
                return best
            self.labels.update(pending_labels)
            if merged_args != original:
                return PolicyDecision(action="redirect", updated_args=merged_args)
            return best
        except Exception as exc:
            self.state = state_before
            # All phases fail closed, including results and final responses.
            # Do not echo callable exception messages that may contain credentials.
            return PolicyDecision(action="deny", reason=f"Policy evaluation failed ({type(exc).__name__})")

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
        raise ValueError("policy must return an explicit decision")
