# Composable Agent Platform — Architecture & Detailed Design

This document defines the production architecture that compiles `agent.yaml` into native harness bundles (`agentspec build`), live governed sessions (`agentspec run`), and cross-harness benchmark runs (`agentspec eval`), collapsing **$M$ capability ecosystems $\times$ $N$ execution harnesses** into **$M + N$**.

---

## 0. Architectural Thesis: $M \times N \rightarrow M + N$ via Five Physical Seams

External harnesses (`claude-sdk`, `codex`, `cursor`, `pi`, `acp:*`, `*-native`) run compiled multi-step loops in isolated processes — they are **not** whitebox Python libraries whose internal step #15 prompt can be monkey-patched in memory.

Every pluggable block in `agent.yaml` is therefore designed to lower deterministically onto the **five physical seams** that real harnesses expose:

| Physical Seam | What Crosses This Seam | Spec Blocks Lowered Here |
|---|---|---|
| **1. Turn Envelope** | Pre-turn composed instructions & `<untrusted_*>` context; post-turn output & async extraction | `instructions`, `memory(auto_inject)`, `rag(passive)`, `guardrails(request/response)` |
| **2. MCP Protocol Bus** | Tools, Resources, Prompts (`HarnessBridge` Reverse MCP + Transparent MCP Proxy) | `mcp`, `tools(builtins/functions/agents)`, `memory(agentic)`, `rag(agentic)` |
| **3. Workspace Staging** | Hermetic session config, `SKILL.md`, `plugin.json`, `.mcp.json`, isolated git worktrees | `plugin`, `skills`, `harness(hermetic)`, `workflow(isolation)` |
| **4. Lifecycle Hook IPC** | `PreToolUse` / `PostToolUse` / ACP permission callbacks over local UDS/HTTP | `guardrails(tool_call/tool_result)` on vendor-native tools (`Bash`, `Edit`) |
| **5. OS Sandbox & L7 Proxy** | Process namespace (`bwrap`/`seatbelt`/container) + MITM egress & credential swap | `sandbox(read/write/mask/egress_rules/credential_proxy)`, Wire-protocol gateway shim |

---

## 1. Core Class Model

```mermaid
classDiagram
    direction TB

    %% ===== Layer 1: Composable Spec AST =====
    class AgentSpec {
        +int spec_version
        +str name
        +str? version
        +PluginImport[] uses
        +PluginManifest? plugin
        +ModelSpec? model
        +Map~str,ModelSpec~ models
        +HarnessSpec? harness
        +WorkflowSpec? workflow
        +str? instructions
        +SkillSource[] skills
        +Map~str,McpServerSpec~ mcp
        +ToolsSpec tools
        +SubAgentSource[] agents
        +MemorySpec? memory
        +RagSpec? rag
        +GuardrailsSpec? guardrails
        +SandboxSpec? sandbox
        +TrajectorySpec? trajectory
        +EvalSource? eval
    }

    AgentSpec *-- "0..*" AgentSpec : agents (isolated)

    %% ===== Layer 2: Compiler, Capability Matrix & Immutable IR =====
    class SpecCompiler {
        +resolve_uses(raw: AgentSpec, resolver: PluginResolver) AgentSpec
        +compile(spec: AgentSpec, registry: HarnessRegistry, strict: bool) AgentPlan
    }

    class AgentPlan {
        <<immutable IR>>
        +str name
        +str resolved_instructions
        +Map~str,ModelSpec~ model_pool
        +HarnessBinding? harness
        +WorkflowGraph? workflow
        +ResolvedMcpPlan mcp_plan
        +ResolvedToolSet bridged_tools
        +SkillBundle[] skills
        +MemoryPlan? memory_plan
        +RagPlan? rag_plan
        +CompiledPolicy[] policies
        +SandboxSpec sandbox
        +TrajectoryPlan trajectory_plan
        +EvalPlan? eval_plan
        +Map~str,AgentPlan~ sub_plans
    }

    class HarnessAdapter {
        +str adapter_id
        +HarnessCapabilities capabilities
        +JSONSchema config_schema
        +stage(plan: AgentPlan, dir: Path, bridge: BridgeEndpoints?) StagedLayout
        +build_executor(plan: AgentPlan, layout: StagedLayout) Executor
    }

    class HarnessCapabilities {
        +IntegrationMode mode
        +bool handles_tools_internally
        +tuple~str~? model_prefixes
        +bool supports_custom_gateway
        +bool supports_llm_phase_hooks
        +bool supports_native_mcp_hooks
        +TraceFidelity trace_fidelity
    }

    SpecCompiler --> AgentSpec : 3-pass validate
    SpecCompiler --> HarnessAdapter : negotiate capabilities
    SpecCompiler --> AgentPlan : emits
    HarnessAdapter *-- "1" HarnessCapabilities

    %% ===== Layer 3: Pluggable Ecosystem Providers (M) =====
    class MemoryProvider {
        <<SPI: mem0 | reme | zep | pgvector | file>>
        +recall(query: str, scopes: ScopeCtx, top_k: int) MemoryItem[]
        +store(items: MemoryItem[], scopes: ScopeCtx)
        +forget(key_or_query: str, scopes: ScopeCtx)
    }

    class RagProvider {
        <<SPI: hybrid | codegraph | ragflow | dify | nim>>
        +retrieve(query: str, sources: str[], principal: Principal?, top_k: int) Chunk[]
        +read_source(uri: str, principal: Principal?) str
    }

    class EvaluatorPlugin {
        <<SPI: trajectory_match | llm_rubric | rag_groundedness | script>>
        +evaluate(case: EvalCase, output: str, trajectory: ATIFTrajectory) EvalScore
    }

    %% ===== Layer 4: Runtime, Bridge & Governance =====
    class Runnable {
        <<protocol>>
        +run_turn(session: SessionState, user_input: Content) AsyncIterator~RuntimeEvent~
        +interrupt(session_id: str) bool
        +close(session_id: str)
    }

    class SingleAgentRuntime {
        +AgentPlan plan
        +Executor executor
        +WorkspaceStager stager
        +HarnessBridge? bridge
        +MemoryProvider? memory
        +RagProvider? rag
        +GuardrailEngine guardrails
        +ATIFEmitter trajectory
    }

    class WorkflowRuntime {
        +WorkflowGraph graph
        +Map~str,Runnable~ step_runners
        +WorktreeManager isolation_mgr
        +ATIFEmitter trajectory
    }

    class HarnessBridge {
        +ReverseMcpGateway mcp_gateway
        +HookIpcServer hook_server
    }

    class EvalRunner {
        +EvalPlan plan
        +EvaluatorPlugin[] evaluators
        +run_matrix(plan: AgentPlan) BenchmarkReport
    }

    Runnable <|.. SingleAgentRuntime
    Runnable <|.. WorkflowRuntime
    WorkflowRuntime o-- "1..*" Runnable : orchestrates across harnesses
    SingleAgentRuntime *-- "0..1" HarnessBridge
    SingleAgentRuntime o-- "0..1" MemoryProvider
    SingleAgentRuntime o-- "0..1" RagProvider
    EvalRunner --> Runnable : drives under cow_sandbox
    EvalRunner o-- "1..*" EvaluatorPlugin : scores ATIF traces
```

---

## 2. Core Flowcharts & Sequence Diagrams

### 2.1 Compile, Capability Negotiation & Three-Command Pipeline (`build` / `run` / `eval`)

```mermaid
flowchart TD
    A[agent.yaml + Local Bundle] --> B[SpecLoader: YAML 1.2 Parse]
    U[uses: Plugin Packs] --> C[PluginResolver: Merge & Provenance]
    B --> C
    C --> P1[Pass 1 · JSON Schema Validation]
    P1 --> ENV[Deploy-Boundary Secret Binding<br/>Expand $ENV · Defer $PLUGIN_ROOT/$PLUGIN_DATA]
    ENV --> P2[Pass 2 · Semantic & Isolation Pass<br/>Tool/Memory/RAG collisions · Workflow DAG & isolation · Containment]
    P2 --> P3[Pass 3 · Harness Capability & Security Gate<br/>Model/gateway lock-in · Hookable phases · Auto MCP proxy routing]
    P3 --> PLAN([Immutable AgentPlan IR])

    PLAN -->|agentspec build --target| EMIT[WorkspaceStager: Emit Static Native Bundle<br/>.claude-plugin / .codex / .pi / mcp.json / hooks.json]
    PLAN -->|agentspec run / serve| TOPO{plan.workflow?}
    PLAN -->|agentspec eval| EVAL[EvalRunner: Spawn Matrix Runs<br/>in cow_sandbox -> Score ATIF v1.8 -> Check Gates]

    TOPO -->|Yes: Cross-Harness DAG| WF[WorkflowRuntime<br/>Per-step worktree/sandbox + structured HandoffSchema]
    TOPO -->|No: Atomic Agent| SA[SingleAgentRuntime]
    WF --> SA
    EVAL --> TOPO

    SA --> LOOP{executor.handles_tools_internally?}
    LOOP -->|False: Whitebox Loop<br/>omnigent / agents-sdk| DIRECT[In-Process Loop · fidelity=full_whitebox]
    LOOP -->|True: Closed CLI / SDK / ACP / Native<br/>claude-sdk · codex · pi · acp:* · *-native| BRIDGED[Hermetic Stage + HarnessBridge<br/>Reverse MCP + Transparent MCP Proxy + Hook IPC]
```

### 2.2 Cross-Harness Turn Execution Across All Five Physical Seams

```mermaid
sequenceDiagram
    autonumber
    participant Client as Caller / UI
    participant RT as SingleAgentRuntime
    participant MemRag as MemoryProvider & RagProvider
    participant GE as GuardrailEngine (CEL / Fn / Prompt)
    participant Bridge as HarnessBridge (MCP Gateway + Hook IPC)
    participant Exec as External Harness (claude-sdk / codex / acp)
    participant ExtMcp as External MCP Server
    participant ATIF as ATIFEmitter

    Client->>RT: run_turn(user_input, principal)
    RT->>GE: evaluate(REQUEST, user_input)
    opt memory.mount in (auto_inject, hybrid) or rag.mount in (passive, hybrid)
        RT->>MemRag: recall(user_input) + retrieve(user_input, principal)
        MemRag-->>RT: Wrap in <untrusted_memory> & <untrusted_knowledge>
    end

    RT->>Exec: Spawn/Reuse in Hermetic Dir + OS Sandbox + CredentialProxy

    loop Multi-Step Reasoning Inside Harness
        alt Seam 4: Harness-Native Tool (Bash / Edit)
            Exec->>Bridge: PreToolUse Hook IPC (tool, args)
            Bridge->>GE: evaluate(TOOL_CALL, tool, args)
            GE-->>Bridge: ALLOW | REDIRECT(args) | ASK | DENY
            Bridge-->>Exec: Hook Decision
            Exec->>Bridge: PostToolUse Hook IPC (result)
            Bridge->>GE: evaluate(TOOL_RESULT, result)
        else Seam 2a: Platform Tool / Agentic Memory / Agentic RAG / Sub-Agent
            Exec->>Bridge: MCP tools/call (memory_recall | knowledge_search | arxiv_search | synthesizer)
            Bridge->>GE: evaluate(TOOL_CALL, name, args)
            Bridge->>MemRag: Execute Memory / RAG (with host RBAC principal) or Tool / Child Runnable
            Bridge->>GE: evaluate(TOOL_RESULT, output)
            Bridge-->>Exec: Sanitized MCP Result
        else Seam 2b: External `mcp` Server (when harness lacks native MCP hooks)
            Exec->>Bridge: MCP tools/call via Transparent MCP Proxy
            Bridge->>GE: evaluate(TOOL_CALL, mcp_tool, args)
            Bridge->>ExtMcp: Forward tools/call
            ExtMcp-->>Bridge: MCP Result
            Bridge->>GE: evaluate(TOOL_RESULT, result)
            Bridge-->>Exec: Policy-Cleared Result
        end
        Exec-->>ATIF: Stream deltas, tool_calls, observations, usage
    end

    Exec-->>RT: TurnComplete(response, usage)
    RT->>GE: evaluate(RESPONSE, response) [incl. optional LLM_SELF_EXAMINE]
    opt memory.write_policy == auto_extract
        RT--)MemRag: Async post-turn episodic/fact extraction
    end
    RT->>ATIF: Redact secrets + stamp extra.fidelity -> flush ATIF v1.8
    RT-->>Client: Final response
```

### 2.3 Cross-Harness `workflow` & `eval` Closed-Loop

```mermaid
flowchart LR
    subgraph WF [WorkflowRuntime · Cross-Harness Orchestration]
        S1[Step 1: plan<br/>claude-sdk + RAG] -->|Structured Handoff JSON| S2A[Step 2a: impl_api<br/>codex · isolation=worktree]
        S1 -->|Structured Handoff JSON| S2B[Step 2b: impl_ui<br/>claude-sdk · isolation=worktree]
        S2A & S2B --> S3[Step 3: verify<br/>Deterministic Tool Gate]
        S3 --> S4[Step 4: cross_review<br/>pi / Gemini · readonly]
        S4 -->|CEL when: rejected & loop < max_loops| S2A
    end

    WF -->|ATIF v1.8 Trajectory<br/>+ subagent_trajectories| ATIF[(ATIF Artifact)]
    ATIF --> EV[EvalRunner<br/>trajectory_match · rag_groundedness · llm_rubric · gates]
    ATIF -->|Filter: fidelity == full_whitebox| RL[SFT / RL Post-Training Pipeline]
```

### 2.4 Session Lifecycle State Machine

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> RUNNING : run_turn()

    RUNNING --> AWAITING_APPROVAL : Guardrail ASK
    AWAITING_APPROVAL --> RUNNING : Approved / Denied / Timeout(fail-closed)

    RUNNING --> AWAITING_CLIENT_TOOL : FunctionTool(runtime="client")
    AWAITING_CLIENT_TOOL --> RUNNING : Client submits output

    RUNNING --> AWAITING_SUBAGENT : Async delegation (mode="async")
    AWAITING_SUBAGENT --> RUNNING : Child inbox wake

    RUNNING --> COMPACTING : Whitebox threshold or Harness CompactionStarted
    COMPACTING --> RUNNING : CompactionComplete

    RUNNING --> COMPLETED : TurnComplete
    COMPLETED --> RUNNING : Next turn (when stateless == false)

    RUNNING --> CANCELLED : interrupt() [cascades to active Child Runnables]
    AWAITING_APPROVAL --> CANCELLED : interrupt()
    AWAITING_CLIENT_TOOL --> CANCELLED : interrupt()
    AWAITING_SUBAGENT --> CANCELLED : interrupt()
    RUNNING --> FAILED : Unrecoverable ExecutorError
```

---

## 3. Engineering Solutions to Real-World Cross-Harness Bottlenecks

1. **Preventing Guardrail Bypass on External `mcp:` Servers**:
   When `guardrails` defines `tool_call` / `tool_result` policies:
   - On harnesses with native MCP hooks (`claude-sdk`, `codex`, `pi`, `cursor`), `WorkspaceStager` mounts external `mcp` servers directly and intercepts `mcp__<server>__<tool>` via `HookIpcServer`.
   - On harnesses **without** native MCP hooks (`acp:*`, `copilot`, `antigravity`), `WorkspaceStager` rewrites staged MCP entries to point at `HarnessBridge.mcp_gateway`, which proxies `tools/call` through `GuardrailEngine` before forwarding upstream. Setting `proxy_mode: direct` on such a harness fails loud in Pass 3.
2. **Eliminating Host Config & Dual-Brain Memory Contamination (`hermetic: true`)**:
   By default, `WorkspaceStager` launches external harnesses in hermetic mode (`ClaudeAgentOptions(setting_sources=[])`, isolated `CODEX_HOME`, Pi `--no-context-files`), guaranteeing that only the `skills`, `mcp`, `memory`, and `rag` declared in `agent.yaml` are active.
3. **Cross-Harness Session Impedance & Parallel Write Safety**:
   Private session files cannot be shared between `claude-sdk` and `codex`. `WorkflowRuntime` enforces explicit `handoff_schema` outputs between steps and provisions per-step Git worktrees or copy-on-write overlays (`isolation: worktree | cow_sandbox`) on parallel `fanout` branches.
4. **Protecting SFT/RL Data from Lossy Black-Box Traces (`extra.fidelity`)**:
   `ATIFEmitter` stamps every emitted ATIF document with `extra.fidelity` derived from `HarnessCapabilities.trace_fidelity` (`full_whitebox`, `bridged_events`, or `tui_observed`). `EvalRunner` scores all three; training exporters accept `full_whitebox` only.
5. **Single Compaction Owner & MCP Context Budget**:
   Live in-session compaction is owned by stateful external harnesses (mirrored via `CompactionComplete`); `harness.compaction` runs only for whitebox loops and cold cross-harness transcript rebuilds. `mcp.<server>.extensions["dev.agent-spec"].allowed_tools` filters upstream tool schemas before they enter the prompt.
6. **Gateway Protocol Shim vs Vendor Lock-In**:
   Pass 3 rejects custom `base_url`/gateway configs on vendor-locked harnesses (`cursor`, `copilot`, `antigravity`). For gateway-capable harnesses with wire-protocol lock-in (e.g. `claude-sdk` speaking Anthropic Messages against an OpenAI-compatible vLLM/SGLang endpoint), the runtime mounts Omnigent's local wire-translation shim (`claude_gateway_shim.py`).

---

## 4. Omnigent Reuse & Package Layout

| Responsibility | Omnigent / Upstream Asset | Strategy |
|---|---|---|
| 25+ Harness `Executor` implementations & ACP catalog | `omnigent/inner/*_executor.py`, `acp_cli_harnesses.py` | **Reuse directly** |
| Subprocess lifecycle & UDS/TCP IPC | `omnigent/runtime/harnesses/process_manager.py` | **Reuse directly** |
| CEL compiler & bounded AST LRU cache | `omnigent/policies/builtins/cel.py` | **Reuse directly** |
| OS sandboxes (`bwrap`, `seatbelt`) & `CredentialProxy` | `omnigent/inner/os_env.py`, `credential_proxy.py`, `egress/` | **Reuse directly** |
| Anthropic ↔ OpenAI wire gateway shim | `omnigent/inner/claude_gateway_shim.py` | **Reuse directly** |
| Legacy `inner/datamodel.py::AgentDef` | `omnigent/spec/omnigent.py` | **Bypass** (replaced by `AgentPlan`) |

```text
agent-spec/
├── schema/                          # Draft 2020-12 JSON Schemas (normative contract)
├── validator/
│   └── agent_spec_validator.py      # YAML 1.2 + 3-pass CLI validator
├── agentspec/                       # Platform core (10 focused modules)
│   ├── types.py                     # Immutable AST (`AgentSpec`), IR (`AgentPlan`), `HarnessCapabilities`
│   ├── loader.py                    # YAML 1.2 parser, `PluginResolver` (`uses:`), deploy-env binding
│   ├── compiler.py                  # 3-pass validation + CEL predicate compilation -> `AgentPlan`
│   ├── registry.py                  # `HarnessRegistry`, `MemoryProvider`, `RagProvider`, `EvaluatorPlugin` SPIs
│   ├── stager.py                    # Unified `WorkspaceStager` (hermetic `run` staging + static `build` export)
│   ├── bridge.py                    # `HarnessBridge` (Reverse MCP + Transparent MCP Proxy + Hook IPC)
│   ├── memory_rag.py                # Dual-mount Envelope + MCP adapters for `memory` and `rag`
│   ├── guardrails.py                # `GuardrailEngine` (CEL / Callable / Prompt + Elicitation)
│   ├── trajectory_eval.py           # `ATIFEmitter` (fidelity-graded ATIF v1.8) + `EvalRunner` matrix
│   └── runtime.py                   # `Runnable`: `SingleAgentRuntime` + cross-harness `WorkflowRuntime`
├── tests/                           # Schema, compiler, capability, and regression tests
└── examples/research-agent/         # End-to-end multi-harness reference bundle
```
