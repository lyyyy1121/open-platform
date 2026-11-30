"""Offline reference contracts, NOT executable adapters or vendor attestations.

Production descriptors must come from a trusted registry via --capabilities.
Reference models/harness/providers allow offline examples without credentials.
"""

from copy import deepcopy

EVENTS = [
    "session.start",
    "session.end",
    "session.error",
    "turn.start",
    "turn.end",
    "user.prompt",
    "model.pre",
    "model.post",
    "tool.pre",
    "tool.post",
]


def descriptor(features=(), **kwargs):
    return {
        "features": list(features),
        "config_schema": {"type": "object", "additionalProperties": False},
        **kwargs,
    }


def builtin_catalog(parameters_schema):
    model = descriptor(
        ["text", "json_schema"],
        context_window=8192,
        input_modalities=["text"],
        parameters_schema=deepcopy(parameters_schema),
    )
    vision = deepcopy(model)
    vision["features"].append("vision")
    vision["input_modalities"].append("image")
    vision["context_window"] = 32768
    local = descriptor(signals=["traces", "metrics", "logs", "trajectory"])
    local["config_schema"] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    }
    return {
        "version": 1,
        "models": {"reference/text": model, "reference/vision": vision},
        "harnesses": {
            "reference": descriptor(
                [
                    "context_assembly",
                    "hooks",
                    "guardrails",
                    "mcp_proxy",
                    "tool_binding",
                ],
                events=EVENTS,
            )
        },
        "providers": {
            "memory:builtin": descriptor(["recall", "store", "forget", "auto_extract"]),
            "rag:builtin": descriptor(["retrieve", "read"]),
            "compression:builtin:truncate": descriptor(strategies=["truncate"]),
            "telemetry:local": local,
            "sandbox:none": descriptor(),
            "sandbox:reference-container": descriptor(
                [
                    "filesystem",
                    "resources",
                    "quotas",
                    "ports",
                    "network_l3",
                    "network_l7",
                    "credentials",
                ],
                requires_template=True,
            ),
        },
        "hooks": {"builtin:observe": descriptor(events=EVENTS, modes=["observe"])},
        "filters": {"reference:content-filter": descriptor(events=EVENTS)},
        "scorers": {
            name: descriptor()
            for name in [
                "builtin:exact_match",
                "builtin:latency_ms",
                "builtin:cost_usd",
            ]
        },
        "packages": {},
        "benchmarks": {},
        "statistics": {},
        "tools": {},
    }
