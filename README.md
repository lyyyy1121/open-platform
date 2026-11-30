# Agent Spec — create and configure Agents with YAML

This repository defines the YAML contract a platform uses to create, configure,
validate, package, and eventually run Agents. **It currently implements schemas,
offline validation, normalization, and conservative migration, not an Agent
runtime, plugin marketplace, policy engine, or deployment service.**

The current format is **`spec_version: 2`**. Version 1 remains available through
an isolated compatibility validator and frozen schemas. See [MIGRATION.md](MIGRATION.md).

```bash
python -m pip install -r requirements.txt
python validator/agent_spec_validator.py --strict examples/minimal-agent/agent.yaml
python validator/agent_spec_validator.py --strict examples/research-agent/agent.yaml
python -m unittest discover -s tests -v
```

The example uses explicitly named **offline reference descriptors**. No model,
network service, hook, sandbox, or scorer is executed by these commands. Real
deployments supply trusted implementation descriptors:

```bash
python validator/agent_spec_validator.py agent.yaml --capabilities /trusted/catalog.json --strict
python validator/agent_spec_validator.py agent.yaml --normalized-output agent.normalized.yaml
```

Unknown implementations produce `unverified` warnings and fail `--strict`.
Successful validation never certifies deployment authorization, signature trust,
resource enforcement, or an adapter's actual availability. The catalog is never
implicitly read from an untrusted Agent bundle.

| Top-level fields | Responsibility |
|---|---|
| `spec_version`, `name`, `version`, `description` | Identity and specification version |
| `models`, `model` | Model definitions; selection, routing, and request overrides |
| `harness`, `runtime` | Execution kernel; lifecycle hooks and whole-run limits |
| `instructions`, `skills`, `tools`, `mcp`, `agents` | Instructions, skills, tool bindings, protocol services, subagents |
| `io` | Optional business input/output schemas; omission keeps the platform chat contract |
| `memory`, `rag`, `context` | Memory operations, knowledge access, context assembly and budgets |
| `guardrails`, `sandbox`, `access` | Runtime policy, isolation requirements, Agent-local access rules |
| `telemetry` | Traces, metrics, logs, ATIF trajectories, additional audit requirements |
| `eval` | Offline evaluation, quality/cost gates, paired variant experiments |
| `uses`, `plugin` | Versioned imports and explicit capability exports |
| `workflow` | Optional reserved graph definition; execution remains deferred |

Only `spec_version` and `name` are required. Absence does not have one universal
meaning: optional capabilities are not enabled, while platform execution,
authorization and mandatory auditing retain their platform baselines. The
[specification](SPEC.md) defines these boundaries and all cross-block rules.

```text
schema/                     Current modular JSON Schemas
schema/v1/                  Frozen version-1 schemas, loaded in isolation
validator/agent_spec_validator.py  CLI and compatibility entry point
validator/v2_validator.py    Structural, semantic and capability checks
validator/component_refs.py Explicit component selection and public-input binding
validator/capabilities.py    Offline reference descriptors
validator/migrate_spec.py    Conservative, non-overwriting migration CLI
tests/                      v1 compatibility and v2 cross-contract regression tests
examples/research-agent/     Complete offline v2 reference bundle
examples/minimal-agent/      Smallest practical authoring example
examples/capability-reuse/   Producer, consumer and explicit fixture catalog
SPEC.md                     Normative v2 contracts
IMPLEMENTATION.md           Implemented boundaries and proposed runtime interfaces
MIGRATION.md                Breaking changes and conversion decisions
```

`plugin.exports` selects already-declared components for distribution. `uses`
declares versioned dependencies; a destination slot explicitly selects an export
with `use: package_alias/kind/name` (or `package_alias/kind` for a singleton).
Dependencies never activate components implicitly. Public inputs are applied only
through `plugin.bindings`, and the resolved configuration is validated again.
The [reuse example](examples/capability-reuse/README.md) demonstrates the complete
static path. Memory and RAG accept either the existing single configuration or
an `instances` map; providers and context references are independent per instance.

These declarations do not publish, execute, or grant permissions. Claude Code /
DeepSeek output formats belong to future exporters;
the platform's authoring schema is not bound to a third-party plugin manifest.
