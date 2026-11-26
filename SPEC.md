# Composable Agent Spec (`agent.yaml`)

An **agent** is assembled from independently-validatable, pluggable capability blocks — reducing **$M$ capability ecosystems $\times$ $N$ execution harnesses** to **$M + N$**.

Every top-level block in `agent.yaml` satisfies two strict criteria:
1. **Ecosystem Independence**: It represents an independent external ecosystem (or cross-harness coordination concern) rather than an internal knob of a single vendor harness.
2. **Physical Seam Compilability**: Without patching closed-source harness binaries, it compiles deterministically onto one or more of the **Five Physical Seams** every harness exposes: **(1) Turn Envelope**, **(2) MCP Protocol Bus**, **(3) Workspace Staging**, **(4) Tool Lifecycle Hook IPC**, and **(5) OS Process Sandbox & L7 Egress Proxy**.

The Draft 2020-12 JSON Schemas in `schema/` and the three-pass compiler check in `validator/agent_spec_validator.py` are the authoritative conformance source of truth.

---

## 1. Standards & Ecosystem Alignment

| Block | Pluggable Ecosystem / Standard | Authority / Reference |
|---|---|---|
| `uses` / `plugin` | **Agent Plugins Specification 1.1.0** (`plugin.json`) | `agentplugins/agent-plugins-spec` |
| `model` / `models` | **LiteLLM** model routing & multi-modal contract | LiteLLM / vLLM / SGLang / Gateways |
| `harness` | **Execution Kernel SPI** (SDK, CLI, ACP, Native TUI) | Omnigent / Claude SDK / Codex / Pi / ACP |
| `workflow` | **Cross-Harness Control-Plane Graph** | NeMo `_type` / LangGraph / Visual Canvas DAG |
| `skills` | **Agent Skills** (`SKILL.md` + `/slash` commands) | `agentskills.io` |
| `mcp` | **Model Context Protocol** (`mcp.json`: Tools, Resources, Prompts) | Agent Plugins 1.1.0 §7.2 + MCP |
| `tools` | **OpenAI Function-Calling** + isolated sub-agent delegation | OpenAI Tools JSON Schema |
| `memory` | **Episodic / Semantic / Procedural Memory** | Mem0 / ReMe / AtomMem / Zep / pgvector |
| `rag` | **Enterprise Knowledge Retrieval & Reranking** | Hybrid / CodeGraph / LlamaIndex / RagFlow / NeMo |
| `guardrails` | **AgentSpec Runtime Enforcement** (`trigger -> CEL -> enforce`) | ICSE 2026 (`arXiv:2503.18666`) + CEL |
| `sandbox` | **OS/Container Isolation & Secretless L7 Proxy** | `bwrap` / Seatbelt / Containers / MITM Proxy |
| `trajectory` | **ATIF v1.8** with trace-fidelity grading | Harbor RFC 0001 (`ATIF-v1.8`) |
| `eval` | **ATIF-Driven Evaluation & Cross-Harness Matrix** | Ragas / Harbor / NeMo Evaluator |

---

## 2. Top-Level Structure

```yaml
spec_version: 1                  # required (const 1)
name: research-agent             # required ([a-zA-Z0-9_-]+)
version: 1.0.0                   # optional SemVer
description: What it does.       # optional summary

# 1. Composition In & Packaging Out (Agent Plugins 1.1.0)
uses:          [ ... ]           # import external plugin packs into this spec
plugin:        { ... }           # export THIS agent as a standard plugin.json bundle

# 2. Execution Control Plane (Node Kernel vs Cross-Harness Graph)
model:         { ... }           # default LLM + input/output modalities
models:        { ... }           # optional named model pool (router / judge / steps)
harness:       { ... }           # node-level adapter + hermetic isolation + compaction
workflow:      { ... }           # optional cross-agent / cross-harness orchestration DAG

# 3. Capabilities & Protocols
instructions:  AGENTS.md         # user-authored prompt (inline text or relative .md path)
skills:        [ ... ]           # SKILL.md directories or inline skills (unifies /commands)
mcp:           { ... }           # first-class MCP servers (Tools + Resources + Prompts)
tools:         { ... ]           # platform-bridged builtins, functions, and agent delegations
agents:        [ ... ]           # isolated sub-agents (each with its own harness & model)

# 4. Stateful Memory & Knowledge Grounding
memory:        { ... }           # pluggable memory backend (auto_inject | agentic | hybrid)
rag:           { ... }           # pluggable retriever, reranker & RBAC passthrough

# 5. Governance, Isolation & Evolution Closed-Loop
guardrails:    { ... }           # CEL rules, callables, or LLM judges (+ MCP proxy guard)
sandbox:       { ... }           # filesystem/network isolation + secretless credential_proxy
trajectory:    { ... }           # ATIF v1.8 recording, redaction & fidelity tagging
eval:          { ... }           # offline dataset, evaluators & cross-harness benchmark matrix
```

Only `spec_version` and `name` are required. YAML documents **must** be parsed with **YAML 1.2** boolean rules (`true`/`false` only — unquoted `on:` is always a string key).

---

## 3. Block Specifications

### 3.1 `uses` & `plugin` — Ecosystem Assembly and Distribution
- **`uses`**: Imports external plugin bundles (`"org/pack@1.2.0"` or `{ref, version, integrity, override, with}`). Singleton blocks follow *local-wins*; named collection entries fail loud on collision unless `override: true`. Scoped template inputs belong in `uses[].with` (no untyped top-level `params` bag).
- **`plugin`**: Validates against `schema/plugin.schema.json` (Agent Plugins 1.1.0 closed manifest). Standard components emit to `skills/<name>/SKILL.md`, `mcp.json`, and `hooks.json`; extended `agent-spec` blocks (`agents`, `memory`, `rag`, `guardrails`, `workflow`, `eval`) are indexed under `extensions["dev.agent-spec"]`.

### 3.2 `model`, `models`, `harness`, `workflow` — Orthogonal Control Plane
- **`model` & `models`**: `ModelSpec` declares `name` (LiteLLM `provider/model`), `modalities` (`input` / `output`), `context_window`, `reasoning_effort`, `max_completion_tokens`, `connection`, `auth` (`api_key | provider | cli_login | oauth | databricks`), and `fallback_models`. `"default"` aliases top-level `model`.
- **`harness` (Node-Level Kernel)**:
  - `adapter`: `omnigent`, `claude-sdk`, `agents-sdk`, `codex`, `cursor`, `antigravity`, `copilot`, `pi`, `<vendor>-native`, `acp:<slug>`, or `custom:<dotted>`.
  - `hermetic` (default `true`): Strips ambient host skills, user-global MCP configs, and local memory files (`~/.claude`, `~/.codex`, ancestor `CLAUDE.md`) so runs are deterministic across machines.
  - `stateless` (default `false`): Single-turn execution without cross-turn history retention.
  - `compaction` (`trigger_threshold`, `recent_window`): **Single Compaction Owner** — governs whitebox loops and cold cross-harness session rebuilds; stateful external harnesses manage live in-session compaction and emit `CompactionComplete`.
- **`workflow` (Cross-Harness Graph Orchestrator)**:
  - Sits **above** individual harnesses (`_type: sequential | fanout | router | loop | supervisor | custom:<dotted>`).
  - Each step in `steps[]` binds **exactly one** `agent` (which may run on any `harness` + `model`) or deterministic `tool`, with `depends_on` DAG edges, `when` CEL guards, `isolation` (`shared | worktree | cow_sandbox | readonly`), and optional `handoff_schema` enforcing structured output contracts across heterogeneous harnesses.
  - When `workflow` is present at top level, `WorkflowRuntime` owns the outer control loop; top-level `harness` (if present) serves solely as the default inherited kernel for sub-agents that omit `harness`.

### 3.3 `instructions`, `skills`, `mcp`, `tools`, `agents`
- **`instructions`**: Portable user-authored prompt; framework lifecycle instructions are appended at runtime only.
- **`skills`**: `SKILL.md` directories or inline objects (`schema/skill.schema.json`). `user_invocable: true` exposes `/<name>` slash commands; `model_invocable: true` enables autonomous model loading; vendor-specific fields live under `x-harness`.
- **`mcp` (Top-Level Protocol Bus)**: Maps 1:1 to Agent Plugins `mcp.json` (`stdio | streamable-http | sse`, `schema/mcp.schema.json`), covering MCP Tools, Resources, and Prompts. `extensions["dev.agent-spec"]` supports `allowed_tools` (preventing context-window bloat) and `proxy_mode` (`auto | gateway | direct`).
- **`tools` & `agents`**:
  - `tools.builtins`: Platform tools (`web_search`, `web_fetch`, `web_read`, …).
  - `tools.functions`: OpenAI function-calling schema (`schema/function-tool.schema.json`) with `runtime: server | client | command | http` and `x-vendor` extension slot.
  - `agents` & `tools.agents`: Sub-agents are directory/YAML paths or inline `AgentSpec` objects, isolated by default (zero implicit tool/skill inheritance). `tools.agents` exposes allowlisted sub-agents for dynamic delegation (`mode: sync | async`, `isolation: shared | worktree | cow_sandbox | readonly`).

### 3.4 `memory` & `rag` — Dual-Mount Stateful and Knowledge Ecosystems
Because closed-loop CLI/SDK harnesses do not expose internal mid-turn Python memory hooks, `memory` and `rag` lower deterministically onto **Turn Envelope** + **Reverse MCP**:
- **`memory`**:
  - `provider`: `builtin | mem0 | reme | atommem | zep | pgvector | file | custom:<dotted>`.
  - `mount`: `auto_inject` (pre-turn recall wrapped in `<untrusted_memory>` + post-turn async extraction), `agentic` (`memory_recall` / `memory_store` / `memory_forget` MCP tools), or `hybrid` (default — both).
  - `scopes`: `per_session | per_user | cross_user`; `write_policy`: `auto_extract | explicit_tool | readonly`.
- **`rag`**:
  - `provider`: `hybrid | codegraph | llamaindex | ragflow | dify | nim_retriever | custom:<dotted>`.
  - `mount`: `agentic` (default — exposes `knowledge_search` / `knowledge_read` MCP tools & resources for multi-hop mid-turn lookup), `passive` (pre-turn `<untrusted_knowledge>` grounding), or `hybrid`.
  - `sources[]` (`{name, index, description}`), `reranker`, `top_k`, and `acl_passthrough: true` (host-side caller principal forwarding for document RBAC without leaking user tokens into the sandbox).

### 3.5 `guardrails`, `sandbox`, `trajectory`, `eval` — Governance & Data Flywheel
- **`guardrails`**:
  - Three policy variants: `rule` (side-effect-free CEL `check` + `enforce`), `function` (callable path or `{path, arguments}`), and `prompt` (LLM classifier with `30`s default budget).
  - **Anti-Bypass MCP Enforcement (`mcp_enforcement: auto | gateway`)**: When a harness lacks native `PreToolUse` hooks for external MCP calls, `auto` transparently routes declared `mcp:` servers through `HarnessBridge`'s MCP proxy so `tool_call` / `tool_result` policies cannot be bypassed.
- **`sandbox`**: `none | auto | linux_bwrap | darwin_seatbelt | container`, `read_paths`, `write_paths` (`copy_on_write`), `mask_paths`, `env_passthrough`, `egress_rules`, and host-bound `credential_proxy` (real tokens never enter the sandbox).
- **`trajectory` (ATIF v1.8 + Fidelity Grading)**: Emits `schema/trajectory.schema.json` documents stamped with `extra.fidelity`:
  - `full_whitebox`: Exact per-LLM-call prompts, reasoning, cache metrics, and logprobs (safe for SFT/RL training).
  - `bridged_events`: Complete tool-call/observation and turn usage via SDK/ACP/MCP bridges (valid for `eval`; filtered from raw token-level RL unless re-tokenized).
  - `tui_observed`: Reconstructed from terminal/RPC mirror (for observability & outcome eval only).
- **`eval` (Cross-Harness Evaluation Suite)**: Inline object or relative YAML path declaring `dataset` (`.jsonl`/`.yaml`), `isolation` (`cow_sandbox | worktree | mock_writes`), optional cross-benchmark `matrix` (`harnesses[]` × `models[]`), pluggable `evaluators[]` (`trajectory_match | llm_rubric | rag_groundedness | script | custom`), and pass/cost/latency `gates`.

---

## 4. Security & Validation Invariants

1. **Two-Stage Variable Resolution**: `${ENV_VAR}` resolves only at trusted deploy/build boundaries (never at runtime for tenant uploads); `${PLUGIN_ROOT}` / `${PLUGIN_DATA}` resolve at workspace staging time and are forbidden in MCP `command`, `url`, and `headers`.
2. **Untrusted Data Framing**: Recalled `memory` items, `rag` chunks, and MCP/tool outputs enter prompts inside explicit untrusted delimiters (`<untrusted_memory>`, `<untrusted_knowledge>`).
3. **Fail-Loud Capability & Safety Checks**: `egress_rules` / `credential_proxy` on `sandbox.type: none`, vendor-locked gateway overrides (`cursor`, `copilot`), model-family mismatches, and `proxy_mode: direct` MCP servers that would bypass `guardrails` all fail at compile time.

```bash
python validator/agent_spec_validator.py --strict examples/research-agent/agent.yaml
```
