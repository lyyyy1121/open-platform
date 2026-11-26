# Composable Agent Platform — Architecture & Detailed Design

This document defines the minimal, complete architecture that turns `agent.yaml` into either **(a) native target-harness artifacts** (`agentspec build`) or **(b) a live governed agent session** (`agentspec run`), reusing Omnigent's executors, sandbox, and CEL policy engine without inheriting its legacy YAML seams.

---

## 0. Core Architectural Decisions (Sharp & Non-Over-Engineered)

1. **Self-Contained `AgentSpec`, Immutable `AgentPlan` IR**:
   `AgentSpec` mirrors `agent.yaml` 1:1 with zero `Extras` side-channels. Compilation lowers `AgentSpec` into an immutable **`AgentPlan`** (resolved imports, validated references, compiled CEL predicates, negotiated harness capabilities). We **do not** compile into Omnigent's legacy `omnigent.inner.datamodel.AgentDef` — Omnigent's modern runtime (`runtime/workflow.py`, `tools/manager.py`, `Executor` subclasses) consumes `AgentSpec` / `Executor` directly, whereas `inner.AgentDef` is a deprecated compatibility shim.
2. **One `WorkspaceStager` for Both Offline Codegen and Online Runtime**:
   Generating a standalone Claude Code / Codex / Pi / NeMo bundle (`agentspec build --target claude-sdk`) and staging a live subprocess session's working directory execute the **exact same projection logic**. One `WorkspaceStager` eliminates duplicated per-harness translators.
3. **Explicit Split on `executor.handles_tools_internally()`**:
   Harnesses divide into two physical execution topologies:
   - **Direct Loop (`handles_tools_internally == False`, e.g. `omnigent`)**: Our runtime drives the LLM ↔ Tool loop directly in-process.
   - **External Harness Loop (`handles_tools_internally == True`, e.g. `claude-sdk`, `codex`, `pi`, `cursor`, `acp:*`, `*-native`)**: The vendor CLI/SDK owns its internal loop. Our runtime attaches capabilities through a single lightweight **`HarnessBridge`** (1 Reverse MCP server exposing `builtins`/`functions`/`agents` + 1 local IPC Hook endpoint intercepting vendor-native `Bash`/`Edit` calls), routing both paths into the **same `GuardrailEngine` and `ATIFEmitter`**.
4. **Composite Orchestration (`Runnable`)**:
   `SingleAgentRuntime` and `WorkflowRuntime` both implement one minimal `Runnable` protocol, so a `workflow` (`sequential | fanout | supervisor | router`) composes heterogeneous child harnesses (`claude-sdk` + `codex` + `agents-sdk`) without nesting special cases inside `Executor`.

---

## 1. Core Class Model

```mermaid
classDiagram
    direction TB

    %% ===== 1. Spec AST Layer =====
    class AgentSpec {
        +int spec_version
        +str name
        +str? version
        +str? description
        +PluginImport[] uses
        +PluginManifest? plugin
        +ModelSpec? model
        +Map~str,ModelSpec~ models
        +HarnessSpec? harness
        +str? instructions
        +InteractionSpec interaction
        +ContextSpec? context
        +SkillSource[] skills
        +ToolsSpec tools
        +SubAgentSource[] agents
        +WorkflowSpec? workflow
        +GuardrailsSpec? guardrails
        +SandboxSpec? sandbox
        +TrajectorySpec? trajectory
        +Map~str,Any~ params
    }

    class PolicySpec {
        <<discriminated: rule | function | prompt>>
        +str name
        +PolicyType type
        +PhaseSelector[] on
        +Map~str,str|list~? condition
        +CelCheck? check
        +FunctionRef? function
        +str? prompt
        +EnforceSpec? enforce
        +str[]? set_labels
    }

    AgentSpec *-- "0..*" PolicySpec : guardrails.policies
    AgentSpec *-- "0..*" AgentSpec : agents (isolated)

    %% ===== 2. Compiler, Capability Matrix & IR =====
    class SpecCompiler {
        +load_and_merge(path: Path, resolver: PluginResolver) AgentSpec
        +compile(spec: AgentSpec, registry: HarnessRegistry, strict: bool) AgentPlan
    }

    class AgentPlan {
        <<immutable IR>>
        +str name
        +str resolved_instructions
        +Map~str,ModelSpec~ model_pool
        +HarnessBinding harness
        +ResolvedToolSet tools
        +SkillBundle[] skills
        +CompiledPolicy[] policies
        +SandboxSpec sandbox
        +TrajectorySpec trajectory
        +WorkflowGraph? workflow
        +Map~str,AgentPlan~ sub_plans
    }

    class HarnessRegistry {
        +register(adapter: HarnessAdapter)
        +resolve(adapter_id: str) HarnessAdapter
    }

    class HarnessAdapter {
        +str adapter_id
        +HarnessCapabilities capabilities
        +JSONSchema config_schema
        +stage_artifacts(plan: AgentPlan, out_dir: Path, bridge: BridgeEndpoints?) StagedLayout
        +build_executor(plan: AgentPlan, layout: StagedLayout) Executor
    }

    class HarnessCapabilities {
        +IntegrationMode mode
        +bool handles_tools_internally
        +tuple~str~? model_prefixes
        +bool supports_llm_phase_hooks
        +bool supports_ask_elicitation
        +tuple~str~ supported_sandboxes
    }

    SpecCompiler --> AgentSpec : validates
    SpecCompiler --> HarnessRegistry : checks capabilities
    SpecCompiler --> AgentPlan : produces
    HarnessRegistry *-- "1..*" HarnessAdapter
    HarnessAdapter *-- "1" HarnessCapabilities

    %% ===== 3. Unified Stager (Static Build + Live Session) =====
    class WorkspaceStager {
        +emit_static_bundle(plan: AgentPlan, target_dir: Path)
        +stage_live_session(plan: AgentPlan, session_dir: Path, bridge: BridgeEndpoints) StagedLayout
    }

    WorkspaceStager --> HarnessAdapter : delegates target files

    %% ===== 4. Runtime, Bridge & Cross-Cutting Governance =====
    class Runnable {
        <<protocol>>
        +run_turn(session: SessionState, user_input: Content) AsyncIterator~RuntimeEvent~
        +interrupt(session_id: str) bool
        +close(session_id: str)
    }

    class SingleAgentRuntime {
        +AgentPlan plan
        +Executor executor
        +ToolManager tool_manager
        +HarnessBridge? bridge
        +GuardrailEngine guardrails
        +ATIFEmitter trajectory
    }

    class WorkflowRuntime {
        +WorkflowGraph graph
        +Map~str,Runnable~ nodes
        +ATIFEmitter trajectory
    }

    class HarnessBridge {
        +ReverseMcpServer mcp_server
        +HookIpcServer hook_server
    }

    class GuardrailEngine {
        +evaluate(phase: Phase, ctx: EvalContext) PolicyDecision
    }

    class ATIFEmitter {
        +on_event(event: ExecutorEvent)
        +attach_subagent(call_id: str, child_traj: Trajectory)
        +flush_turn() TrajectoryStep[]
    }

    class Executor {
        <<omnigent SPI>>
        +run_turn(messages, tools, system_prompt, config) AsyncIterator~ExecutorEvent~
        +handles_tools_internally() bool
        +interrupt_session(session_key: str) bool
    }

    Runnable <|.. SingleAgentRuntime
    Runnable <|.. WorkflowRuntime
    WorkflowRuntime o-- "1..*" Runnable : orchestrates
    SingleAgentRuntime *-- "0..1" HarnessBridge
    SingleAgentRuntime --> Executor : drives
    SingleAgentRuntime --> GuardrailEngine
    SingleAgentRuntime --> ATIFEmitter
    HarnessBridge --> ToolManager : dispatches tools/sub-agents
    HarnessBridge --> GuardrailEngine : gates MCP & native hooks
```

---

## 2. Core Lifecycle & Execution Flows

### 2.1 Compile, Capability Negotiation & Dual-Output Pipeline (`build` vs `run`)

```mermaid
flowchart TD
    YAML[agent.yaml + Local Assets] --> L[SpecLoader: YAML 1.2 Parse]
    USES[uses: External Plugins] --> PR[PluginResolver: Discover & Merge<br/>Scalars: local-wins · Named items: fail-loud unless override]
    L --> PR
    PR --> P1[Pass 1 · JSON Schema Conformance]
    P1 --> ENV[Deploy-Boundary Secret Binding<br/>Expand authorized $ENV · Defer $PLUGIN_ROOT/$PLUGIN_DATA]
    ENV --> P2[Pass 2 · Semantic & Containment Pass<br/>Sub-agent isolation · Tool/skill collisions · Workflow DAG cycle check]
    P2 --> P3[Pass 3 · Harness Capability Check<br/>Model family · Hookable phases · Sandbox backend]
    P3 --> IR([Immutable AgentPlan IR])

    IR -->|agentspec build --target| B1[WorkspaceStager.emit_static_bundle]
    B1 --> OUT1([Standalone Artifacts:<br/>plugin.json / .claude-plugin / mcp.json / skills / NeMo YAML])

    IR -->|agentspec run / serve| R0{plan.workflow present?}
    R0 -->|Yes| WF[WorkflowRuntime<br/>Mount child Runnables per node]
    R0 -->|No| SA[SingleAgentRuntime]
    WF --> SA

    SA --> MODE{executor.handles_tools_internally?}
    MODE -->|False: In-Process Loop<br/>omnigent| T1[Direct Loop:<br/>Runtime drives Executor ↔ GuardrailEngine ↔ ToolManager]
    MODE -->|True: External SDK / CLI / ACP / Native<br/>claude-sdk · codex · pi · acp:* · *-native| T2[Bridged Loop:<br/>Start HarnessBridge + Stage MCP/Hook configs + Spawn Sandbox]
```

### 2.2 Cross-Harness Turn Execution, Dual-Path Guardrails & Delegation Sequence

When `handles_tools_internally == True`, custom tools/sub-agents enter through `ReverseMcpServer` while vendor-native tools (`Bash`, `Edit`, `Write`) enter through `HookIpcServer` (`PreToolUse` / `PostToolUse`), converging on one `GuardrailEngine` and one `ATIFEmitter`:

```mermaid
sequenceDiagram
    autonumber
    participant Caller as Client / UI
    participant RT as SingleAgentRuntime
    participant GE as GuardrailEngine (CEL / Fn / Prompt)
    participant Bridge as HarnessBridge (MCP + Hook IPC)
    participant Exec as Executor (claude-sdk / codex / acp)
    participant Child as Child Runnable (Isolated Sub-Agent)
    participant ATIF as ATIFEmitter

    Caller->>RT: run_turn(user_input)
    RT->>GE: evaluate(REQUEST, user_input)
    alt Decision == DENY
        GE-->>Caller: Blocked error + ATIF Step
    else Decision == ASK
        GE->>Caller: ElicitationRequest (timeout = ask_timeout)
        Caller-->>GE: Approve / Deny
    end

    RT->>Exec: run_turn(messages, composed_prompt = user_instructions + framework_suffix)

    loop Internal Harness Iterations
        alt Path A: Vendor-Native Tool (e.g. Bash / Edit)
            Exec->>Bridge: PreToolUse Hook IPC (tool, args)
            Bridge->>GE: evaluate(TOOL_CALL, tool, args)
            alt ALLOW or REDIRECT(updated_args)
                GE-->>Bridge: Proceed (with optional rewritten args)
                Bridge-->>Exec: Allow
                Exec->>Exec: Execute inside bwrap/seatbelt + CredentialProxy
                Exec->>Bridge: PostToolUse Hook IPC (output)
                Bridge->>GE: evaluate(TOOL_RESULT, output)
            else ASK / DENY / INVOKE_ACTION
                GE-->>Exec: Elicit user or block/substitute action
            end
        else Path B: Spec-Declared Function / Builtin / Sub-Agent / Client Tool
            Exec->>Bridge: MCP tools/call (name, args)
            Bridge->>GE: evaluate(TOOL_CALL, name, args)
            alt Sub-Agent Delegation (tools.agents)
                Bridge->>Child: run_turn(task) [isolated tools, own harness/model]
                Child-->>Bridge: Summary + Child ATIF Trajectory
                Bridge->>ATIF: attach_subagent(call_id, child_trajectory)
            else Client-Runtime Function (runtime == "client")
                Bridge->>Caller: Suspend & emit ClientToolCall
                Caller-->>Bridge: Submit ClientToolResult
            else Server / Command / HTTP Function or Builtin
                Bridge->>Bridge: ToolManager.execute(name, args)
            end
            Bridge->>GE: evaluate(TOOL_RESULT, result)
            Bridge-->>Exec: MCP Result
        end
        Exec-->>ATIF: Stream deltas, tool_calls, observations, token metrics
    end

    Exec-->>RT: TurnComplete(response, usage)
    RT->>GE: evaluate(RESPONSE, response)
    opt Decision == LLM_SELF_EXAMINE
        GE->>GE: Run reflection pass (30s classifier budget) -> revised response
    end
    RT->>ATIF: Scrub redact regexes -> flush ATIF v1.8 Step & FinalMetrics
    RT-->>Caller: Final response
```

### 2.3 Session & Suspension State Machine

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> RUNNING : run_turn()

    RUNNING --> AWAITING_APPROVAL : Guardrail ASK
    AWAITING_APPROVAL --> RUNNING : Approved
    AWAITING_APPROVAL --> RUNNING : Denied / Timeout (inject policy error)

    RUNNING --> AWAITING_CLIENT_TOOL : FunctionTool(runtime="client")
    AWAITING_CLIENT_TOOL --> RUNNING : Client submits output

    RUNNING --> AWAITING_SUBAGENT : Async delegation (mode="async")
    AWAITING_SUBAGENT --> RUNNING : Child inbox wake

    RUNNING --> COMPACTING : tokens >= trigger_threshold * context_window
    COMPACTING --> RUNNING : CompactionComplete

    RUNNING --> COMPLETED : TurnComplete (idle, waiting next turn)
    COMPLETED --> RUNNING : Next user message

    RUNNING --> CANCELLED : interrupt() [cascades to active Child Runnables]
    AWAITING_APPROVAL --> CANCELLED : interrupt()
    AWAITING_CLIENT_TOOL --> CANCELLED : interrupt()
    AWAITING_SUBAGENT --> CANCELLED : interrupt()
    RUNNING --> FAILED : Unrecoverable ExecutorError
```

---

## 3. Component Design Details

### 3.1 `PluginResolver` — Deterministic Composition (`uses:`)
1. Resolves each `uses` entry from local path or registry tarball (verifying `integrity: sha256:...` when pinned).
2. Discovers standard Agent Plugins 1.1.0 components (`skills/*/SKILL.md`, `mcp.json`, `hooks.json`) plus extended components declared under `plugin.json -> extensions["dev.agent-spec"]`.
3. Merges into the consuming `AgentSpec`:
   - **Scalars / singletons** (`model`, `sandbox`, `trajectory`, `context`): *local spec wins* over imported defaults.
   - **Named collections** (`tools.functions`, `tools.mcp`, `skills`, `agents`, `guardrails.policies`): duplicate names **fail loud** unless the import sets `override: true`. Every merged item retains provenance (`source_plugin`) for diagnostics.

### 3.2 `WorkspaceStager` — Single Projection Table
`WorkspaceStager` materializes `AgentPlan` to target layouts (used identically for static `build` and live `run`):

| Spec Block | `claude-sdk` / `claude-native` | `codex` / `codex-native` | `pi` / `pi-native` | `acp:*` | Portable Plugin (`build`) |
|---|---|---|---|---|---|
| `plugin` | `.claude-plugin/plugin.json` | — | — | — | `plugin.json` (1.1.0) |
| `instructions` | `ClaudeAgentOptions.system_prompt` | `AGENTS.md` / developer msg | `--system-prompt` / `--append` | `session/new` prompt | `AGENTS.md` |
| `skills` | `--plugin-dir` (`skills/*/SKILL.md`) | `.codex/skills/` + `load_skill` | `--skill` flags | MCP `load_skill` | `skills/*/SKILL.md` |
| `tools.mcp` + Bridge | `mcpServers` (SDK + `.mcp.json`) | `config.toml` `mcp_servers` | `.pi/mcp.json` | `session/new` `mcpServers` | `mcp.json` |
| `guardrails` (native tools) | `hooks.json` (`PreToolUse`/`PostToolUse`) | router hook / exec policy | extension `before_tool` | ACP permission gate | `hooks.json` |

### 3.3 `GuardrailEngine` — CEL Lowering & Enforcement
- **Predicate Lowering**: `type: rule` (and optional `check` pre-filters on `function`/`prompt` policies) compile `check.expr` once at `SpecCompiler.compile()` time via Omnigent's `omnigent.policies.builtins.cel.cel_policy` (`cel-python` with bounded AST LRU cache). No `eval()` or arbitrary code execution.
- **Evaluation Order**: `PhaseSelector.matches` → `condition` (cheap in-memory label check) → `check` (CEL over `{phase, tool_name, args, result, labels, state}`) → `function` / `prompt` evaluator → compose strictest `enforce` (`DENY > ASK > REDIRECT/INVOKE_ACTION/LLM_SELF_EXAMINE > ALLOW`) → apply `set_labels` mutations.

### 3.4 `ATIFEmitter` — Streaming Deltas to ATIF v1.8 Ledger
- Buffers per-iteration `TextChunk` / `ReasoningChunk` deltas and `ToolCallRequest` items into a monotonic ATIF `Step` (`step_id` starting at `1`).
- Joins `ToolCallComplete` outputs back to `Observation.results[]` via `source_call_id == tool_call_id`.
- When a `tools.agents` call completes, embeds the child's `Trajectory` (with `trajectory_id` and `session_id`) into `subagent_trajectories[]` and writes `subagent_trajectory_ref` on the corresponding parent observation result.
- Applies compiled `trajectory.redact` regexes across `message`, `reasoning_content`, `tool_calls[].arguments`, and `observation` **before** flushing to `jsonl` / `jsonl.zstd` / `otel-logs` / `file`.

---

## 4. Omnigent Reuse Boundary

| Capability | Omnigent Module | Action |
|---|---|---|
| 25+ Harness Executors (`claude-sdk`, `codex`, `pi`, `acp`, `*-native`, `omnigent`) | `omnigent/inner/*_executor.py`, `acp_cli_harnesses.py` | **Reuse directly** via `Executor` SPI |
| Subprocess lifecycle & UDS/TCP IPC | `omnigent/runtime/harnesses/process_manager.py` | **Reuse directly** |
| Community harness entry points & capability model | `omnigent/harness_plugins.py`, `harness_capabilities.py` | **Reuse & align** with `HarnessCapabilities` |
| CEL expression compiler & cache | `omnigent/policies/builtins/cel.py` | **Reuse directly** for `check.expr` |
| OS sandboxes (`bwrap`, `seatbelt`) + secretless MITM proxy | `omnigent/inner/os_env.py`, `credential_proxy.py`, `egress/` | **Reuse directly** for `sandbox` |
| Prompt composition boundary (user vs framework instructions) | `omnigent/runtime/prompt.py` | **Reuse directly** |
| Legacy `inner/datamodel.py::AgentDef` & `spec/omnigent.py` | `omnigent/spec/omnigent.py` | **Bypass** (deprecated two-dialect bridge) |

---

## 5. Minimal Package Layout & Implementation Sequence

```text
agent-spec/
├── schema/                          # Draft 2020-12 JSON Schemas (authoritative spec)
├── validator/
│   └── agent_spec_validator.py      # YAML 1.2 + 3-pass CLI validator (schema + compile + capability)
├── agentspec/                       # Runtime & codegen library (8 focused modules)
│   ├── types.py                     # Immutable dataclasses: AgentSpec, AgentPlan, HarnessCapabilities
│   ├── loader.py                    # YAML 1.2 loader, PluginResolver (`uses:`), deploy-env binding
│   ├── compiler.py                  # 3-pass validation + CEL check compilation -> AgentPlan
│   ├── registry.py                  # HarnessRegistry + Omnigent Executor & entry-point bindings
│   ├── stager.py                    # WorkspaceStager (serves both `build` export and live session staging)
│   ├── bridge.py                    # HarnessBridge (ReverseMcpServer + HookIpcServer)
│   ├── guardrails.py                # GuardrailEngine (ALLOW/ASK/DENY/REDIRECT/INVOKE_ACTION/SELF_EXAMINE)
│   ├── trajectory.py                # ATIFEmitter (delta aggregation, subagent linking, redaction, sinks)
│   └── runtime.py                   # Runnable: SingleAgentRuntime + WorkflowRuntime
├── tests/                           # Schema, compiler, stager, and mock-executor E2E tests
└── examples/research-agent/         # Reference multi-harness agent bundle
```

### Delivery Sequence
1. **Foundation (`types.py`, `loader.py`, `compiler.py`)**: Parse `agent.yaml` (YAML 1.2), resolve `uses:`, emit `AgentPlan`.
2. **Direct Loop (`registry.py`, `runtime.py`)**: Wire `omnigent` in-process executor + `ToolManager` + isolated sub-agent delegation.
3. **Unified Stager & Bridged Harnesses (`stager.py`, `bridge.py`)**: Enable `agentspec build` static export and live `claude-sdk` / `codex` / `pi` / `acp:*` execution via `HarnessBridge`.
4. **Governance & Observability (`guardrails.py`, `trajectory.py`, `WorkflowRuntime`)**: Wire CEL/Prompt/Hook enforcement, ATIF v1.8 emission, and declarative multi-agent workflows.
