# agent-spec — Composable Open Agent Specification

A harness-agnostic specification for assembling, generating, running, and evaluating AI agents. It reduces **$M$ capability ecosystems $\times$ $N$ execution harnesses** to **$M + N$** by lowering every pluggable block onto five universal physical seams (Turn Envelope, MCP Bus, Workspace Staging, Lifecycle Hooks, and OS Sandbox + L7 Proxy).

```text
agent-spec/
├── SPEC.md                          # Normative specification & physical-seam contracts
├── IMPLEMENTATION.md                # Architecture, class model, execution flows & engineering guards
├── schema/                          # Draft 2020-12 JSON Schemas (conformance source of truth)
│   ├── agent-spec.schema.json       # Top-level composable spec (model, harness, workflow, memory, rag, guardrails, eval)
│   ├── plugin.schema.json           # plugin    -> Agent Plugins Specification 1.1.0 (plugin.json)
│   ├── skill.schema.json            # skills    -> Agent Skills open standard (SKILL.md + /commands)
│   ├── mcp.schema.json              # mcp       -> Agent Plugins 1.1.0 mcp.json (Tools, Resources, Prompts)
│   ├── function-tool.schema.json    # tools     -> OpenAI function-calling JSON Schema
│   └── trajectory.schema.json       # trajectory-> ATIF v1.8 (+ trace fidelity grading)
├── validator/
│   └── agent_spec_validator.py      # YAML 1.2 + 3-pass validator CLI (schema, compile, capability)
├── tests/
│   └── test_validator.py            # Automated positive & negative conformance suite
└── examples/research-agent/         # Reference multi-harness bundle exercising every pluggable slot
    ├── agent.yaml
    ├── AGENTS.md
    ├── plugin.json
    ├── skills/deep-search/SKILL.md
    └── evals/cases.jsonl
```

## First-Class Pluggable Slots ($M + N$)

| Slot | Pluggable Ecosystem / Standard | Lowering Seam Across Harnesses |
|---|---|---|
| `uses` / `plugin` | Agent Plugins Specification 1.1.0 (`plugin.json`) | Compile-time merge / static bundle export |
| `model` / `models` | LiteLLM (`provider/model` + modalities) | Gateway routing + wire-protocol shim |
| `harness` | `omnigent`, `claude-sdk`, `codex`, `pi`, `acp:*`, `*-native` | `Executor` SPI + hermetic host isolation |
| `workflow` | Cross-harness DAG (`sequential`, `fanout`, `router`, `loop`) | `WorkflowRuntime` + worktree isolation + structured handoff |
| `skills` | Agent Skills (`SKILL.md` + `/slash` commands) | Workspace staging (`--plugin-dir` / `--skill` / MCP) |
| `mcp` | Model Context Protocol (`mcp.json`) | Native mount + automatic transparent MCP proxy for guardrails |
| `tools` + `agents` | OpenAI Function-Calling + isolated sub-agents | `HarnessBridge` Reverse MCP Server |
| `memory` | `mem0`, `reme`, `atommem`, `zep`, `pgvector`, `file` | Turn Envelope (`<untrusted_memory>`) + Reverse MCP tools |
| `rag` | `hybrid`, `codegraph`, `llamaindex`, `ragflow`, `dify`, `nim` | Turn Envelope (`<untrusted_knowledge>`) + RBAC-aware MCP tools |
| `guardrails` | ICSE 2026 AgentSpec (`rule` CEL / `function` / `prompt`) | `Pre/PostToolUse` Hook IPC + MCP Gateway interception |
| `sandbox` | `linux_bwrap`, `darwin_seatbelt`, `container` | Process wrapper + L7 `egress_rules` & `credential_proxy` |
| `trajectory` + `eval` | Harbor ATIF v1.8 + `trajectory_match` / `rag_groundedness` / `llm_rubric` | Fidelity-graded ATIF ledger -> Cross-harness benchmark matrix |

## Validate & Run Tests

```bash
pip install pyyaml jsonschema referencing
python validator/agent_spec_validator.py --strict examples/research-agent/agent.yaml
python -m unittest discover -s tests -v
```
