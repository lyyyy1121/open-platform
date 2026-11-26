# Composable Agent Spec (`agent.yaml`)

An **agent** is assembled from independently-validatable blocks — like Terraform resources or a Kubernetes PodSpec. Every block conforms to an established open standard where one exists, so skills, MCP configs, function schemas, plugin manifests, and trajectories remain portable outside this platform. Execution is routed through a single `harness:` seam: swap `harness.adapter` (or compile to a target harness's native artifact layout) without rewriting the agent.

The JSON Schemas in `schema/` and the three-pass validator in `validator/agent_spec_validator.py` are the authoritative conformance source of truth.

> **Design lineage.** Distills and unifies three production systems:
> - **omnigent** (`AgentSpec`, recursive sub-agent bundles, secretless sandbox & credential proxy, multi-harness executors)
> - **NVIDIA NeMo Agent Toolkit** (`_type` workflow discriminators, named multi-model routing, reusable function/MCP registries)
> - **deepseek-harness** (composable preset layers, `SKILL.md` skills, structured event ledgers)

---

## 1. Standards Alignment

| Block | Conforms to | Authority / Version |
|---|---|---|
| `plugin` | **Agent Plugins Specification** (`plugin.json`) | `agentplugins/agent-plugins-spec` v1.1.0 |
| `skills` | **Agent Skills** (`SKILL.md` + YAML frontmatter) | `agentskills.io` |
| `tools.mcp` | **Agent Plugins `mcp.json`** wrapping **Model Context Protocol** | Agent Plugins 1.1.0 §7.2 + MCP |
| `tools.functions` | **OpenAI Function-Calling JSON Schema** | OpenAI Tools API |
| `guardrails` | **AgentSpec Runtime Enforcement Model** (`trigger -> check -> enforce`) | ICSE 2026 (`arXiv:2503.18666`) + CEL |
| `trajectory` | **ATIF** — Agent Trajectory Interchange Format | Harbor RFC 0001 (`ATIF-v1.8`) |
| `model` / `models` | **LiteLLM** provider-prefixed model identifier | LiteLLM (`provider/model-id`) |
| `workflow` | **NeMo Agent Toolkit** `_type` orchestration discriminator | NVIDIA NeMo Agent Toolkit |

---

## 2. Top-Level Structure

```yaml
spec_version: 1                  # required (const 1)
name: my-agent                   # required ([a-zA-Z0-9_-]+)
version: 1.0.0                   # optional SemVer
description: What it does.       # optional summary

uses:          [ ... ]           # compose external Agent Plugins / packs into this spec
plugin:        { ... }           # package THIS agent as an Agent Plugins 1.1.0 artifact

model:         { ... }           # default LLM (optional when harness owns model selection)
models:        { ... }           # optional named model pool for workflows & judge policies
harness:       { ... }           # pluggable execution adapter + retry/timeout budget
instructions:  AGENTS.md         # inline string OR relative .md path (user-authored only)
interaction:   { ... }           # conversational flag + input/output modalities
context:       { ... }           # context compaction thresholds + scoped session memories

skills:        [ ... ]           # SKILL.md directories or inline skills (unifies /commands)
tools:         { ... }           # builtins, functions, mcp servers, sub-agent delegations
agents:        [ ... ]           # isolated sub-agents (directory/file paths OR inline specs)
workflow:      { ... }           # optional declarative orchestration graph (NeMo _type)
guardrails:    { ... }           # CEL rules, Python callables, or LLM-judge policies
sandbox:       { ... }           # filesystem/network isolation + secretless credential proxy
trajectory:    { ... }           # ATIF v1.8 recording, redaction, and sink policy
params:        { ... }           # opaque user key-value parameters for skills and tools
```

Only `spec_version` and `name` are required. YAML files **must** be parsed with **YAML 1.2** boolean rules (`true`/`false` only — unquoted keys like `on:` are strings, never booleans).

---

## 3. Block Specifications

### 3.1 `uses` & `plugin` — Composition In, Packaging Out
- **`uses` (Composition Input)**: Imports external plugin bundles merged before validation (`"org/pack@1.2.0"`, `"./packs/security"`, or `{ref, version, integrity, override}`). Scalar fields follow *local-wins*; named collection entries (`tools`, `skills`, `agents`, `policies`) fail loud on collision unless `override: true`.
- **`plugin` (Packaging Output)**: Validates against `schema/plugin.schema.json` (Agent Plugins 1.1.0 closed manifest: `$schema`, `name`, `displayName`, `version`, `description`, `author`, `homepage`, `repository`, `license`, `keywords`, `extensions`). Standard components are emitted to fixed locations (`skills/<name>/SKILL.md`, `mcp.json`, `hooks.json`); extended `agent-spec` components (`agents`, `functions`, `guardrails`, `workflow`, `sandbox`) are indexed under `extensions["dev.agent-spec"]` so packaged artifacts remain 100% conformant with standard Agent Plugins loaders.

### 3.2 `model` & `models` — Single Default + Optional Named Pool
- **`model`**: Default `ModelSpec` (`name` in LiteLLM `provider/model` format, `context_window`, `reasoning_effort`, `max_completion_tokens`, `connection`, `auth` discriminator `api_key | provider | cli_login | oauth | databricks`, `fallback_models`, `extra`). Optional when the target harness manages its own model/subscription.
- **`models`**: Named map of `ModelSpec` entries for multi-model orchestration (`workflow.llm_name`) or lightweight guardrail classifiers (`guardrails.policies[].model`). The reserved name `"default"` implicitly resolves to top-level `model`.

### 3.3 `harness` — Single Pluggability Seam
- `adapter`: Canonical executor identifier:
  - **In-process loop**: `omnigent`
  - **SDK / CLI / ACP harnesses**: `claude-sdk`, `agents-sdk`, `codex`, `cursor`, `antigravity`, `copilot`, `pi`, `acp:<slug>`
  - **Native TUI harnesses**: `<vendor>-native` (e.g. `claude-native`, `codex-native`, `devin-native`)
  - **Custom SPI**: `custom:<dotted.path>`
- `timeout` (wall-clock seconds), `max_iterations`, `retry` (`RetryPolicy` shared across L0 SDK client retries and L2 turn retries), and `config` (validated against the adapter's own config schema).

### 3.4 `instructions`, `interaction`, `context`
- **`instructions`**: Portable user-authored prompt (inline text or relative `.md` file). Runtime lifecycle/inbox instructions are framework-owned and appended after user instructions at execution time — never written into `agent.yaml`.
- **`interaction`**: `conversational` (`bool`) and `modalities.input` (`text | image | audio | video | file`) / `modalities.output` (`text | image | audio`).
- **`context`**:
  - `compaction`: `trigger_threshold` (`(0, 1]`, default `0.8`) and `recent_window` (protected recent iterations, default `5`).
  - `memory`: Named stores with `scope: per_session | per_user | cross_user`.

### 3.5 `skills` — Unified Skills & Slash Commands
Each entry is a relative path to `skills/<dir>` (containing `SKILL.md`) or an inline object validating against `schema/skill.schema.json`.
- Portable fields: `name` (kebab-case), `description`, `license`, `compatibility`, `user_invocable` (exposes `/<name>` slash command when `true`), `model_invocable` (allows autonomous model selection when `true`), `metadata`, `content`.
- Vendor-specific extensions (`allowed-tools`, `effort`, `model`) live under `x-harness` and are ignored by portable runtimes.

### 3.6 `tools` & `agents` — Capabilities and Isolated Delegation
- **`tools.builtins`**: Platform tools (`web_search`, `web_fetch`, `web_read`, …) as `"name"` or `{name, ...config}`.
- **`tools.functions`**: OpenAI function-calling schema (`schema/function-tool.schema.json`) with portable `runtime`:
  - `server` (default): `callable` as dotted path (`mytools.arxiv.search`) or bundle-relative file (`./tools/arxiv.py:search`).
  - `client`: caller-executed tool; suspends the turn until client submits output.
  - `command`: local executable (`command` + `args`).
  - `http`: webhook endpoint (`url`).
  - Vendor-specific backends (e.g. catalog SQL functions) attach metadata under `x-vendor`.
- **`tools.mcp`**: Named map of MCP servers (`stdio | streamable-http | sse`, `schema/mcp.schema.json`). Per-server tool allowlists and call timeouts are declared under `extensions["dev.agent-spec"]` (`allowed_tools`, `timeout`).
- **`tools.agents` & `agents`**:
  - `agents` declares isolated sub-agents as relative directory/YAML paths (`"agents/synthesizer"`) or inline `AgentSpec` objects. Sub-agents inherit **zero** parent tools or skills.
  - `tools.agents` is an explicit allowlist exposing sub-agents for delegation (`"synthesizer"` or `{name, mode: sync|async, pass_history, max_sessions, isolation: shared|worktree}`).

### 3.7 `workflow` — Declarative Control-Plane Orchestration
Optional NeMo-aligned orchestration graph (`_type: react_agent | sequential | fanout | supervisor | router | custom:<dotted>`). Supports `llm_name` (validated against `model`/`models`), `tool_names`, `agent_names`, `steps[]` (`{id, agent?, tool?, llm_name?, depends_on?}` — statically checked for missing references and DAG cycles), `max_retries`, and `config`.

### 3.8 `guardrails` — Runtime Enforcement (`rule | function | prompt`)
Contains `ask_timeout` (default `86400`s; fail-closed to `DENY` on expiry), typed session `labels` (`initial` + allowed `values`), and ordered `policies[]` with three discriminated variants:
1. **`type: rule` (Declarative CEL)**: `on` triggers + side-effect-free `check: {lang: cel, expr: "..."}` + `enforce`. Zero Python code required; machine-verifiable and LLM-synthesizable.
2. **`type: function` (Callable)**: `function` (`"pkg.mod.fn"` or `{path, arguments}`), optional `check` pre-filter, `config`, `set_labels`, optional `enforce`.
3. **`type: prompt` (LLM Judge)**: `on` triggers + `prompt` rubric + optional `model` + `timeout` (default `30`s) + `enforce`.

**Triggers (`on`)**: `request`, `response`, `llm_request`, `llm_response`, `tool_call[:<tool>]`, `tool_result[:<tool>]`.  
**Enforcement (`enforce.action`)**: `allow`, `ask` (human approval elicitation), `deny` (halt/sentinel), `redirect` (rewrite tool args via `params`), `invoke_action` (run corrective tool), `llm_self_examine` (reflection pass).

### 3.9 `sandbox` — Isolation & Secretless Credential Proxy
- `type`: `none | auto | linux_bwrap | darwin_seatbelt | container`.
- Filesystem controls: `cwd`, `read_paths`, `write_paths` (`string` or `{path, copy_on_write}`), `mask_paths`, `env_passthrough`.
- Network & Secretless Credentials: `allow_network`, `egress_rules` (`"[METHODS] host[/path-glob]"`), and `credential_proxy` (`{host, scheme, from_env, username?, inject_env?}`). Real credentials stay in the host process and are injected into outbound traffic by the egress proxy — never exposed inside the sandbox environment.

### 3.10 `trajectory` — ATIF v1.8 Emission Policy
Configures runtime trajectory recording (`format: ATIF`, `schema_version: ATIF-v1.8`, `record` field selector, pre-sink `redact` regexes, `sink: jsonl | jsonl.zstd | otel-logs | file`). Emitted trajectory artifacts validate against `schema/trajectory.schema.json`, including embedded `subagent_trajectories` (each carrying required `trajectory_id` and `session_id`).

---

## 4. Security & Variable Resolution Invariants

1. **Two-Stage Placeholder Expansion**:
   - **Deploy / Build Boundary (`${ENV_VAR}`)**: Expanded only in trusted operator builds or client-side packaging. Tenant-uploaded bundles **never** expand `${ENV_VAR}` on a multi-tenant server.
   - **Mount / Stage Boundary (`${PLUGIN_ROOT}`, `${PLUGIN_DATA}`)**: Expanded by the workspace stager once bundle and data directories are materialized. Per Agent Plugins 1.1.0 §7.2, these placeholders are permitted in MCP `args`, `env`, and `cwd`, and **forbidden** in `command`, `url`, and `headers`.
2. **Path Containment**: Every relative path (`instructions`, `skills`, `agents`, `./` function callables, MCP `cwd`) must resolve inside the owning agent's root directory; `..` escapes and absolute paths are rejected at compile time.
3. **Fail-Closed Gates**: Policy evaluation failures on `request` and `tool_call` phases, as well as expired `ask_timeout` approvals, fail closed to `DENY`.

---

## 5. Three-Pass Validation CLI

`validator/agent_spec_validator.py` runs three deterministic passes:
1. **SCHEMA Pass**: Validates the root document and every sub-block against Draft 2020-12 JSON Schemas in `schema/`.
2. **COMPILE Pass**: Verifies path containment, `AGENTS.md` / `SKILL.md` / `plugin.json` / `mcp.json` artifacts, sub-agent directory isolation, tool/skill/delegation uniqueness, `workflow` references & DAG acyclicity, guardrail label invariants, and sandbox enforcement consistency (`egress_rules` / `credential_proxy` forbidden on `sandbox.type: none`).
3. **CAPABILITY Pass**: Validates model-family compatibility and hookable guardrail phases against the selected `harness.adapter` capability profile (`--strict` promotes capability warnings to errors).

```bash
python validator/agent_spec_validator.py --strict examples/research-agent/agent.yaml
```
