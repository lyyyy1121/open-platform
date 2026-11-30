"""Semantic checks for platform declarations; no external services are contacted."""

from __future__ import annotations

import copy
import math
import re
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry

from .diagnostics import DiagnosticReport
from .loader import resolve_contained_path

AUDIT_EVENTS = {
    "config_change",
    "permission_change",
    "secret_read",
    "data_delete",
    "approval_decision",
    "policy_publish",
    "bypass",
    "audit_query",
}
BUILTIN_ROLES = {"approver", "auditor", "bypass-role", "agent-dev"}


def seconds(value: str) -> float:
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(ms|s|m|h|d)", value)
    if not match:
        raise ValueError("invalid duration")
    result = (
        float(match[1])
        * {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]]
    )
    if not math.isfinite(result) or result <= 0:
        raise ValueError("duration must be finite and positive")
    return result


def deep_merge(base: dict, overlay: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in overlay.items():
        result[key] = (
            deep_merge(result[key], value)
            if isinstance(value, dict) and isinstance(result.get(key), dict)
            else copy.deepcopy(value)
        )
    return result


def _params(model: dict, location: str, report: DiagnosticReport) -> dict:
    params = copy.deepcopy(model.get("modelParams", {}))
    for old, new in (
        ("reasoning_effort", "reasoning_effort"),
        ("max_completion_tokens", "max_output_tokens"),
        ("extra", "extra"),
    ):
        if old in model:
            if new in params and params[new] != model[old]:
                report.error(
                    "E_MODEL_PARAM_CONFLICT",
                    location,
                    f"{old} conflicts with modelParams.{new}",
                )
            else:
                params[new] = copy.deepcopy(model[old])
    if "response_format" in params:
        try:
            Draft202012Validator.check_schema(params["response_format"])
        except Exception:
            report.error(
                "E_OUTPUT_SCHEMA",
                location + ".modelParams.response_format",
                "invalid JSON Schema",
            )
    if params.get("thinking_budget", 0) > params.get("max_output_tokens", math.inf):
        report.error(
            "E_MODEL_BUDGET",
            location,
            "thinking_budget cannot exceed max_output_tokens",
        )
    if (
        params
        and model.get("context_window")
        and params.get("max_output_tokens", 0) >= model["context_window"]
    ):
        report.error(
            "E_MODEL_BUDGET", location, "output tokens must leave space for input"
        )
    if params:
        model["modelParams"] = params
    return params


def normalize_models(
    default: dict | None,
    pool: dict,
    report: DiagnosticReport,
    prefix: str,
    catalog: dict | None = None,
) -> tuple[dict | None, dict]:
    pool = copy.deepcopy(pool)
    for key, model in pool.items():
        _params(model, f"{prefix}models.{key}", report)
    default = copy.deepcopy(default)
    params = _params(default, prefix + "model", report) if default is not None else {}
    routing = (default or {}).get("routing")
    candidates = [default] if default is not None else []
    required = set()
    if routing:
        if "fallback_models" in default:
            report.error(
                "E_MODEL_ROUTING_CONFLICT",
                prefix + "model",
                "routing replaces fallback_models; use one spelling",
            )

        def resolve(reference: str) -> dict | None:
            if reference in pool and reference != "default":
                return copy.deepcopy(pool[reference])
            if (
                reference == default.get("name")
                or "/" in reference
                or (catalog is not None and reference in catalog)
            ):
                return {"name": reference}
            report.error(
                "E_UNRESOLVED_MODEL",
                prefix + "model.routing",
                "routing target must name a models entry or a provider/model id",
            )
            return None

        primary = resolve(routing["primary"])
        if primary is not None:
            if default.get("name") and default["name"] != primary["name"]:
                report.error(
                    "E_MODEL_ROUTING_CONFLICT",
                    prefix + "model",
                    "name and routing.primary refer to different models",
                )
            default = deep_merge(primary, default)
            default["name"] = primary["name"]
        candidates = [default]
        seen = {default.get("name")}
        for entry in routing.get("fallback", []):
            candidate = resolve(entry["model"])
            if candidate is None:
                continue
            if candidate["name"] in seen:
                report.error(
                    "E_MODEL_ROUTING_CYCLE",
                    prefix + "model.routing",
                    "primary/fallback targets must be distinct",
                )
            seen.add(candidate["name"])
            candidate["modelParams"] = {**candidate.get("modelParams", {}), **params}
            candidates.append(candidate)
        retry = routing.get("retry", {})
        if "timeout" in retry and "timeoutMs" in retry:
            report.error(
                "E_MODEL_ROUTING_CONFLICT",
                prefix + "model.routing.retry",
                "use timeout or timeoutMs, not both",
            )
        if retry.get("onExhausted") == "queue" and not retry.get("queue"):
            report.error(
                "E_MODEL_QUEUE",
                prefix + "model.routing.retry",
                "queue exhaustion policy requires a queue reference",
            )
        required = set(routing.get("capabilityFilter", {}).get("require", []))
    # Catalog is supplied by the caller/platform, never self-certified by agent.yaml.
    for candidate in candidates + [
        value for key, value in pool.items() if key != "default"
    ]:
        _params(candidate, prefix + "model", report)
        name = candidate.get("name")
        requested = candidate.get("modelParams", {})
        required_here = (
            required if any(candidate is routed for routed in candidates) else set()
        )
        if not requested and not required_here and catalog is None:
            continue
        if catalog is None:
            report.info(
                "I_MODEL_METADATA_REQUIRED",
                prefix + "model",
                "parameter support/capabilities require trusted model catalog metadata at admission",
            )
            continue
        metadata = catalog.get(name)
        if metadata is None:
            report.error(
                "E_MODEL_METADATA_MISSING",
                prefix + "model",
                "model is absent from the supplied catalog",
            )
            continue
        try:
            parameter_schema = metadata["parameters"]
            Draft202012Validator.check_schema(parameter_schema)
            Draft202012Validator(parameter_schema, registry=Registry()).validate(
                requested
            )
        except Exception:
            report.error(
                "E_MODEL_PARAMETER_UNSUPPORTED",
                prefix + "model.modelParams",
                "parameters do not satisfy the model catalog contract",
            )
        if not required_here.issubset(metadata.get("capabilities", [])):
            report.error(
                "E_MODEL_CAPABILITY",
                prefix + "model.routing",
                "a route candidate lacks required capabilities",
            )
        if (
            metadata.get("context_window")
            and requested.get("max_output_tokens", 0) >= metadata["context_window"]
        ):
            report.error(
                "E_MODEL_BUDGET",
                prefix + "model.modelParams",
                "output budget exceeds catalog input/output capacity",
            )
        if metadata.get("context_window"):
            if candidate.get("context_window", 0) > metadata["context_window"]:
                report.error(
                    "E_MODEL_BUDGET",
                    prefix + "model.context_window",
                    "declared capacity exceeds trusted model capacity",
                )
            candidate.setdefault("context_window", metadata["context_window"])
    if default is not None:
        pool["default"] = default
    return default, pool


def validate_platform(
    spec: dict,
    model: dict | None,
    memory: dict | None,
    rag: dict | None,
    guards: dict,
    roots: dict,
    root: Path | None,
    prefix: str,
    report: DiagnosticReport,
) -> dict:
    def error(code, location, message):
        report.error(code, prefix + location, message)

    def unique(values, location):
        if len(values) != len(set(values)):
            error("E_DUPLICATE_DECLARATION", location, "names/ids must be unique")

    # Validate authored durations, including values not consumed by any current backend.
    duration_keys = {
        "max_duration",
        "timeout",
        "total_timeout",
        "backoff",
        "retention",
        "interval",
        "slow_threshold",
        "late_grace",
        "max_duration_per_run",
        "sync_interval",
        "p95",
    }

    def walk(value, path):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in duration_keys and isinstance(item, str):
                    try:
                        seconds(item)
                    except ValueError:
                        error(
                            "E_DURATION",
                            path + "." + key,
                            "duration must be finite and positive",
                        )
                if key not in {
                    "config",
                    "params",
                    "headers",
                    "header",
                    "resource_attributes",
                    "metadata",
                    "extra",
                    "response_format",
                }:
                    walk(item, path + "." + key)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                walk(item, path + f"[{i}]")

    for key in ("runtime", "context", "telemetry", "identity", "sandbox", "model"):
        walk(spec.get(key, {}), key)
    walk(guards, "guardrails")

    context = spec.get("context")
    if context:
        if "compaction" in spec.get("harness", {}):
            error(
                "E_CONTEXT_CONFLICT",
                "context",
                "context assembly replaces harness.compaction; configure one owner",
            )
        sources = context.get("sources", [])
        names = [s["name"] for s in sources]
        unique(names, "context.sources")
        for source in sources:
            ref = source.get("ref")
            if ref == "memory" and memory is None:
                error(
                    "E_CONTEXT_SOURCE",
                    "context.sources",
                    "memory source is not configured",
                )
            elif (
                ref
                and ref != "memory"
                and not (
                    ref.startswith("rag.")
                    and any(
                        s["name"] == ref[4:] for s in (rag or {}).get("sources", [])
                    )
                )
            ):
                error(
                    "E_CONTEXT_SOURCE",
                    "context.sources",
                    "source ref must identify configured memory or rag.<source>",
                )
        assembly = context["assembly"]
        capacity = (model or {}).get("context_window")
        output = (
            (model or {})
            .get("modelParams", {})
            .get("max_output_tokens", (model or {}).get("max_completion_tokens", 0))
        )
        available = max(0, capacity - output) if capacity else None

        def amount(value, base):
            return (
                float(value[:-1]) / 100 * base
                if isinstance(value, str) and base is not None
                else (float(value) if not isinstance(value, str) else None)
            )

        budget = amount(assembly["budget"], available)
        reserve = amount(assembly.get("reserve_for_conversation", "25%"), budget)
        if budget is None and isinstance(assembly.get("reserve_for_conversation"), int):
            error(
                "E_CONTEXT_CAPACITY",
                "context.assembly",
                "token reservation with percentage budget requires model capacity",
            )
        if isinstance(assembly["budget"], str) and float(assembly["budget"][:-1]) <= 0:
            error(
                "E_CONTEXT_BUDGET", "context.assembly.budget", "budget must be positive"
            )
        if available is not None and budget is not None and budget > available:
            error(
                "E_CONTEXT_BUDGET",
                "context.assembly.budget",
                "budget exceeds model capacity after output reservation",
            )
        if budget is not None and reserve is not None and reserve > budget:
            error(
                "E_CONTEXT_BUDGET",
                "context.assembly.reserve_for_conversation",
                "conversation reservation exceeds context budget",
            )
        quotas = assembly.get("quotas", {})
        if not set(quotas).issubset(names):
            error(
                "E_CONTEXT_QUOTA_SOURCE",
                "context.assembly.quotas",
                "quota refers to an undeclared context source",
            )
        remaining = (
            budget - reserve if budget is not None and reserve is not None else None
        )
        allocations = [amount(v, remaining) for v in quotas.values()]
        if remaining is not None and sum(allocations) > remaining + 1e-9:
            error(
                "E_CONTEXT_QUOTAS",
                "context.assembly.quotas",
                "quotas exceed retrieval budget after conversation reservation",
            )
        elif remaining is None and quotas:
            if all(isinstance(v, str) for v in quotas.values()):
                if sum(float(v[:-1]) for v in quotas.values()) > 100 + 1e-9:
                    error(
                        "E_CONTEXT_QUOTAS",
                        "context.assembly.quotas",
                        "percentage quotas exceed 100%",
                    )
            else:
                error(
                    "E_CONTEXT_CAPACITY",
                    "context.assembly",
                    "token quotas with percentage budgets require model.context_window",
                )
        compression = context.get("compression", {})
        if "protected_spans" in compression and not {
            "system",
            "tool_call_and_result",
        }.issubset(compression["protected_spans"]):
            error(
                "E_CONTEXT_PROTECTION",
                "context.compression.protected_spans",
                "system instructions and tool-call/result pairs must remain protected",
            )
        if (
            compression.get("strategy")
            and compression.get("compressor", {}).get("methods")
            and compression["strategy"] not in compression["compressor"]["methods"]
        ):
            error(
                "E_COMPRESSOR_METHOD",
                "context.compression",
                "selected strategy is not declared by the compressor",
            )
        if assembly.get("on_entry") and not compression.get("entry_compaction"):
            error(
                "E_ENTRY_COMPACTION",
                "context.compression",
                "on_entry requires an entry_compaction declaration",
            )

    telemetry = copy.deepcopy(spec.get("telemetry", {}))
    if set(telemetry.get("resource_attributes", {})) & {
        "tenant_id",
        "agent_id",
        "principal_id",
    }:
        error(
            "E_TELEMETRY_IDENTITY",
            "telemetry.resource_attributes",
            "platform identity attributes cannot be supplied by the Agent",
        )
    if "trajectory" in spec:
        if "trajectory" in telemetry and telemetry["trajectory"] != spec["trajectory"]:
            error(
                "E_TRAJECTORY_CONFLICT",
                "telemetry.trajectory",
                "legacy trajectory and telemetry.trajectory conflict",
            )
        telemetry.setdefault("trajectory", copy.deepcopy(spec["trajectory"]))
    audit = telemetry.get("audit", {})
    if "events" in audit and not AUDIT_EVENTS.issubset(audit["events"]):
        error(
            "E_AUDIT_FLOOR",
            "telemetry.audit.events",
            "mandatory platform audit events cannot be removed",
        )
    buckets = telemetry.get("metrics", {}).get("latency_buckets", [])
    if buckets != sorted(buckets):
        error(
            "E_METRIC_BUCKETS",
            "telemetry.metrics.latency_buckets",
            "histogram boundaries are milliseconds and must be increasing",
        )

    sandbox = spec.get("sandbox", {})
    if sandbox.get("type") == "none" and any(k != "type" for k in sandbox):
        error(
            "E_SANDBOX_DISABLED",
            "sandbox",
            "type none cannot carry isolation or provisioning settings",
        )
    if "network" in sandbox and any(
        k in sandbox for k in ("egress_rules", "allow_network")
    ):
        error(
            "E_SANDBOX_NETWORK_CONFLICT",
            "sandbox.network",
            "use network or legacy network fields, not both",
        )
    if "template" in sandbox and "container_image" in sandbox:
        error(
            "E_SANDBOX_TEMPLATE_CONFLICT",
            "sandbox.template",
            "template and container_image are alternative image sources",
        )
    if "provider" in sandbox and not any(
        k in sandbox for k in ("template", "container_image")
    ):
        error(
            "E_SANDBOX_TEMPLATE",
            "sandbox",
            "a provider declaration requires template or container_image",
        )
    unique([f["target"] for f in sandbox.get("files", [])], "sandbox.files")
    for item in sandbox.get("files", []):
        file_root = roots.get("sandbox", root)
        if file_root is None:
            error(
                "E_SANDBOX_FILE",
                "sandbox.files",
                "file source requires an owning bundle root",
            )
        else:
            path = resolve_contained_path(
                file_root, item["source"], prefix + "sandbox.files", report
            )
            if path is not None and not path.is_file():
                error(
                    "E_SANDBOX_FILE",
                    "sandbox.files",
                    "declared source file does not exist",
                )
        if ".." in item["target"].split("/"):
            error(
                "E_SANDBOX_FILE",
                "sandbox.files",
                "sandbox target must not traverse directories",
            )

    filters = guards.get("filters", [])
    unique([(f["filter_id"], f["stage_scope"]) for f in filters], "guardrails.filters")
    policy = guards.get("filter_policy", {})
    if policy and not filters:
        error(
            "E_FILTER_REFERENCE",
            "guardrails.filter_policy",
            "filter policy requires at least one filter",
        )
    if not set(policy.get("critical_categories", [])).issubset(
        policy.get("categories", {})
    ):
        error(
            "E_FILTER_CATEGORY",
            "guardrails.filter_policy",
            "critical category must be configured",
        )
    if policy.get("streaming", {}).get("stream_first") and any(
        v["action"] in {"block", "redact"}
        for v in policy.get("categories", {}).values()
    ):
        error(
            "E_FILTER_STREAMING",
            "guardrails.filter_policy.streaming",
            "blocking/redaction requires buffered output, not stream_first",
        )
    package = guards.get("policy", {}).get("package", {})
    for key in ("rules", "tests"):
        if key in package:
            package_root = roots.get("guardrails.policy", root)
            if package_root is None:
                error(
                    "E_POLICY_PACKAGE_PATH",
                    "guardrails.policy.package",
                    "relative policy package requires an owning root",
                )
            else:
                path = resolve_contained_path(
                    package_root,
                    package[key],
                    prefix + "guardrails.policy.package." + key,
                    report,
                )
                if path is not None and not path.is_dir():
                    error(
                        "E_POLICY_PACKAGE_PATH",
                        "guardrails.policy.package." + key,
                        "rules/tests directory does not exist",
                    )

    permissions = spec.get("identity", {}).get("permissions", {})
    roles = [r["name"] for r in permissions.get("roles", [])]
    unique(roles, "identity.permissions.roles")
    if set(roles) & BUILTIN_ROLES:
        error(
            "E_ROLE_REDEFINITION",
            "identity.permissions.roles",
            "built-in roles cannot be redefined",
        )
    known_roles = set(roles) | BUILTIN_ROLES
    for binding in permissions.get("bindings", []):
        if not set(binding["roles"]).issubset(known_roles):
            error(
                "E_ROLE_REFERENCE",
                "identity.permissions.bindings",
                "binding refers to an undeclared role",
            )
    statements = permissions.get("statements", [])
    unique([s["sid"] for s in statements], "identity.permissions.statements")
    for statement in statements:
        if (
            statement["principal"]["type"] == "role"
            and statement["principal"]["id"] not in known_roles
        ):
            error(
                "E_ROLE_REFERENCE",
                "identity.permissions.statements",
                "statement refers to an undeclared role",
            )
    return telemetry


def validate_eval(
    evaluation: dict,
    valid_models: set[str],
    prefix: str,
    report: DiagnosticReport,
    variant_check=None,
) -> None:
    def error(code, path, message):
        report.error(code, prefix + "eval." + path, message)

    for block, key in (("efficiency", "p95"), ("scorer", "timeout")):
        if key in evaluation.get(block, {}):
            try:
                seconds(evaluation[block][key])
            except ValueError:
                error(
                    "E_DURATION",
                    block + "." + key,
                    "duration must be finite and positive",
                )
    for name in evaluation.get("matrix", {}).get("models", []):
        if name not in valid_models and "/" not in name:
            error(
                "E_UNRESOLVED_MODEL", "matrix.models", "unknown matrix model reference"
            )
    if ("benchmark" in evaluation and "dataset" in evaluation) or (
        "evaluators" in evaluation
        and any(k in evaluation for k in ("metrics", "correctness", "scorer"))
    ):
        error(
            "E_EVAL_CONFLICT",
            "",
            "do not mix legacy dataset/evaluators with the new benchmark/scoring contract",
        )
    if "p95" in evaluation.get(
        "efficiency", {}
    ) and "max_p95_latency_s" in evaluation.get("gates", {}):
        error("E_EVAL_CONFLICT", "efficiency", "latency threshold has two owners")
    metrics = evaluation.get("metrics", [])
    ids = [m["metric_id"] for m in metrics]
    if len(ids) != len(set(ids)):
        error("E_EVAL_METRIC", "metrics", "metric ids must be unique")
    correctness = evaluation.get("correctness", {})
    method = correctness.get("method")
    required = {
        "reference": "reference_field",
        "assertions": "assertions",
        "llm_judge": "judge",
    }.get(method)
    if required and not correctness.get(required):
        error("E_EVAL_CORRECTNESS", "correctness", f"{method} requires {required}")
    if any(m.get("requires_reference") for m in metrics) and not correctness.get(
        "reference_field"
    ):
        error(
            "E_EVAL_REFERENCE",
            "correctness.reference_field",
            "reference-dependent metrics need a reference field",
        )
    judge = correctness.get("judge", {}).get("model")
    if judge and judge not in valid_models and "/" not in judge:
        error(
            "E_UNRESOLVED_MODEL",
            "correctness.judge.model",
            "unknown judge model reference",
        )
    if correctness.get("pass_rule") == "weighted" and any(
        "weight" not in m for m in metrics
    ):
        error(
            "E_EVAL_WEIGHT",
            "metrics",
            "weighted scoring requires a weight on every metric",
        )
    experiment = evaluation.get("experiments")
    if not experiment:
        return
    selected = experiment["metrics"]
    if not set(selected).issubset(ids):
        error(
            "E_EXPERIMENT_METRIC",
            "experiments.metrics",
            "experiment metrics must be declared by eval.metrics",
        )
    variants = experiment["variants"]
    if len({v["name"] for v in variants}) != len(variants):
        error(
            "E_EXPERIMENT_VARIANT",
            "experiments.variants",
            "variant names must be unique",
        )

    def flatten(value, path=()):
        if isinstance(value, dict) and value:
            return {
                k: v
                for key, item in value.items()
                for k, v in flatten(item, (*path, key)).items()
            }
        return {path: value}

    flattened = [flatten(v["config"]) for v in variants]
    keys = set().union(*(set(v) for v in flattened))
    missing = object()
    changed = [
        key
        for key in keys
        if any(
            v.get(key, missing) != flattened[0].get(key, missing) for v in flattened[1:]
        )
    ]
    if experiment.get("single_factor", False) and len(changed) != 1:
        error(
            "E_EXPERIMENT_FACTOR",
            "experiments.variants",
            "single-factor experiment requires exactly one varying configuration path",
        )
    for i, variant in enumerate(variants):
        if not set(variant["config"]).issubset(
            {
                "instructions",
                "model",
                "models",
                "harness",
                "context",
                "memory",
                "rag",
                "sandbox",
                "guardrails",
                "plugins",
            }
        ):
            error(
                "E_EXPERIMENT_CONFIG",
                f"experiments.variants[{i}].config",
                "variant may only overlay Agent behavior fields; use instructions, not prompt",
            )
        elif variant_check:
            variant_check(variant["config"], i)
    assignment = experiment["assignment"]
    ratios = assignment.get("ratios", [])
    if assignment["mode"] == "paired":
        if ratios:
            error(
                "E_EXPERIMENT_ASSIGNMENT",
                "experiments.assignment",
                "paired variants use the same cases and do not split ratios",
            )
    elif assignment["mode"] != "fixed" or ratios:
        if len(ratios) != len(variants) or not math.isclose(
            sum(ratios), 1, abs_tol=1e-9
        ):
            error(
                "E_EXPERIMENT_ASSIGNMENT",
                "experiments.assignment.ratios",
                "one positive ratio per variant must sum to 1",
            )
    if assignment["mode"] == "stratified" and not assignment.get("strata"):
        error(
            "E_EXPERIMENT_ASSIGNMENT",
            "experiments.assignment",
            "stratified assignment requires strata",
        )
    if assignment["mode"] == "fixed" and not assignment.get("assignment_file"):
        error(
            "E_EXPERIMENT_ASSIGNMENT",
            "experiments.assignment",
            "fixed assignment requires assignment_file",
        )
    significance = experiment["significance"]
    if significance["method"] == "bayesian":
        if "alpha" in significance or "posterior_probability" not in significance:
            error(
                "E_EXPERIMENT_SIGNIFICANCE",
                "experiments.significance",
                "Bayesian decisions require posterior_probability, not alpha",
            )
    elif "alpha" not in significance or "posterior_probability" in significance:
        error(
            "E_EXPERIMENT_SIGNIFICANCE",
            "experiments.significance",
            "frequentist decisions require alpha",
        )
    for gate in experiment.get("guardrails", []):
        if gate["metric"] not in ids or gate.get("min", -math.inf) > gate.get(
            "max", math.inf
        ):
            error(
                "E_EXPERIMENT_GATE",
                "experiments.guardrails",
                "gate needs a declared metric and ordered min/max",
            )
