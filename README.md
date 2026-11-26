# agent-spec — Composable Agent Specification

A Terraform-style, harness-agnostic specification for assembling, generating, and running AI agents. An agent is composed from **independently-validatable blocks**, each aligned with an established open standard, and interpreted through a single pluggable `harness:` seam.

```text
agent-spec/
├── SPEC.md                          # Normative specification & block formats
├── IMPLEMENTATION.md                # Architecture, class model, and execution flows
├── schema/                          # Draft 2020-12 JSON Schemas (source of truth)
│   ├── agent-spec.schema.json       # Top-level composable spec (+ ModelSpec, PolicySpec, RetryPolicy)
│   ├── plugin.schema.json           # plugin        -> Agent Plugins Specification 1.1.0 (plugin.json)
│   ├── skill.schema.json            # skills        -> Agent Skills open standard (SKILL.md)
│   ├── mcp.schema.json              # tools.mcp     -> Agent Plugins 1.1.0 mcp.json (MCP)
│   ├── function-tool.schema.json    # tools.functions -> OpenAI function-calling JSON Schema
│   └── trajectory.schema.json       # trajectory    -> ATIF v1.8 (Agent Trajectory Interchange Format)
├── validator/
│   └── agent_spec_validator.py      # YAML 1.2 + 3-pass validator CLI (schema, compile, capability)
└── examples/research-agent/         # Reference multi-harness bundle exercising every block
    ├── agent.yaml
    ├── AGENTS.md
    ├── plugin.json
    └── skills/deep-search/SKILL.md
```

## Standards Alignment

| Block | Standard | Reference |
|---|---|---|
| `plugin` | Agent Plugins Specification 1.1.0 (`plugin.json`) | `agentplugins/agent-plugins-spec` |
| `skills` | Agent Skills (`SKILL.md` + frontmatter, unifies `/commands`) | `agentskills.io` |
| `tools.mcp` | Agent Plugins `mcp.json` (Model Context Protocol) | `modelcontextprotocol.io` |
| `tools.functions` | OpenAI Function-Calling JSON Schema | OpenAI Tools API |
| `guardrails` | AgentSpec Runtime Enforcement (`trigger -> check -> enforce` + CEL) | ICSE 2026 (`arXiv:2503.18666`) |
| `trajectory` | ATIF v1.8 | `harbor-framework/harbor` RFC 0001 |
| `model` / `models` | LiteLLM provider-prefixed model identifier | `litellm` |
| `workflow` | NeMo Agent Toolkit `_type` orchestration discriminator | NVIDIA NeMo Agent Toolkit |

## Validate an Agent Bundle

```bash
pip install pyyaml jsonschema referencing
python validator/agent_spec_validator.py --strict examples/research-agent/agent.yaml
# OK: agent spec validates (schema + compile + capability passes).
```

Exit codes: `0` valid · `1` validation error(s) · `2` unrecoverable load error.  
Editors and language servers can bind `schema/agent-spec.schema.json` directly for real-time authoring validation; the CLI adds YAML 1.2 strict parsing, cross-block semantic resolution, path-containment & sub-agent isolation checks, workflow DAG cycle detection, and harness capability verification.
