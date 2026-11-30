"""Immutable domain types for AgentSpec AST, Plugin containers, AgentPlan IR, and Harness SPI."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


PLATFORM_FACETS = ("model", "models", "runtime", "context", "telemetry", "sandbox", "eval")


@dataclass(frozen=True)
class HarnessCapabilities:
    """Evidence-backed static capability declaration for one HarnessAdapter."""

    adapter_id: str
    aliases: tuple[str, ...] = ()
    integration_mode: str = "cli-subprocess"  # in-process | sdk-cli | acp | cordis-bundle
    handles_tools_internally: bool = True
    model_prefixes: tuple[str, ...] | None = None  # None = multi-vendor
    supports_custom_gateway: bool = True
    mcp_transports: tuple[str, ...] = ("stdio", "streamable-http", "sse")
    supports_native_mcp_hooks: bool = True
    supports_llm_phase_hooks: bool = False
    supports_ask_elicitation: bool = True
    supports_native_subagents: bool = False
    native_plugin_format: str | None = None  # claude-plugin | codex-plugin | pi-package | dsh-bundle
    min_recommended_version: str | None = None
    trace_fidelity: str = "bridged_events"  # full_whitebox | bridged_events | tui_observed
    supports_native_sandbox: bool = False


@dataclass(frozen=True)
class HostReadiness:
    """Result of `HarnessAdapter.probe_host()` preflight check on the current machine."""

    adapter_id: str
    binary_name: str
    binary_path: str | None
    detected_version: str | None
    auth_ready: bool
    status: str  # ready | binary-missing | version-too-low | needs-auth
    detail: str = ""


@dataclass(frozen=True)
class SkillBundle:
    name: str
    description: str
    content: str
    source_dir: Path | None = None
    user_invocable: bool = False
    model_invocable: bool = True
    compatibility: str | None = None
    x_harness: dict[str, Any] = field(default_factory=dict)
    origin_plugin: str = "@self"


@dataclass(frozen=True)
class McpServerPlan:
    name: str
    transport: str  # stdio | streamable-http | sse
    config: dict[str, Any]
    allowed_tools: tuple[str, ...] | None = None
    via_gateway: bool = False
    origin_plugin: str = "@self"


@dataclass(frozen=True)
class FunctionToolPlan:
    name: str
    description: str
    runtime: str  # server | client | command | http
    parameters: dict[str, Any]
    callable_ref: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    timeout: int | None = None
    origin_plugin: str = "@self"
    source_root: Path | None = None


@dataclass(frozen=True)
class SubAgentDelegationPlan:
    name: str
    mode: str  # sync | async
    isolation: str  # shared | worktree | cow_sandbox | readonly
    pass_history: bool
    strategy: str  # native_projection | runtime_bridge
    plan: AgentPlan


@dataclass(frozen=True)
class CompiledPolicy:
    name: str
    policy_type: str  # rule | function | prompt
    triggers: tuple[str, ...]
    condition: dict[str, list[str]]
    cel_expr: str | None = None
    function_path: str | None = None
    function_args: dict[str, Any] = field(default_factory=dict)
    prompt_rubric: str | None = None
    model_ref: str | None = None
    enforce_action: str = "deny"
    enforce_reason: str = ""
    enforce_params: dict[str, Any] = field(default_factory=dict)
    set_labels: tuple[str, ...] = ()
    origin_plugin: str = "@self"


@dataclass(frozen=True)
class LoadedPluginPackage:
    """Normalized representation of an Open, Hybrid, Native, or `@self` plugin container."""

    plugin_id: str
    kind: str  # open | hybrid | native | self
    version: str | None
    root_dir: Path | None
    native_ecosystem: str | None = None  # claude-code | codex | pi | deepseek-harness | None
    dependencies: dict[str, str] = field(default_factory=dict)
    config_schema: dict[str, dict[str, Any]] = field(default_factory=dict)
    resolved_config: dict[str, Any] = field(default_factory=dict)
    sensitive_keys: frozenset[str] = frozenset()
    compatibility_harnesses: dict[str, str] = field(default_factory=dict)
    required_capabilities: tuple[str, ...] = ()
    skills: tuple[SkillBundle, ...] = ()
    mcp_servers: dict[str, dict[str, Any]] = field(default_factory=dict)
    tools: dict[str, Any] = field(default_factory=dict)
    hooks: dict[str, Any] = field(default_factory=dict)
    memory: dict[str, Any] | None = None
    rag: dict[str, Any] | None = None
    guardrails: dict[str, Any] | None = None
    agents: tuple[Any, ...] = ()
    vendor_overlays: dict[str, dict[str, Any]] = field(default_factory=dict)
    on_mismatch: str = "error"
    on_partial_match: str = "warn_degrade"
    override: bool = False
    platform_facets: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentPlan:
    """Immutable compiled IR produced by `SpecCompiler` and consumed by Stagers & Runtimes."""

    spec_version: str
    name: str
    version: str
    description: str
    root_dir: Path | None
    adapter_id: str
    hermetic: bool
    plugin_only: bool
    stateless: bool
    timeout: int
    max_iterations: int
    retry: dict[str, Any]
    compaction: dict[str, Any]
    harness_config: dict[str, Any]
    default_model: dict[str, Any] | None
    model_pool: dict[str, dict[str, Any]]
    instructions: str
    skills: tuple[SkillBundle, ...]
    mcp_servers: tuple[McpServerPlan, ...]
    builtins: tuple[dict[str, Any], ...]
    functions: tuple[FunctionToolPlan, ...]
    delegations: tuple[SubAgentDelegationPlan, ...]
    sub_agents: dict[str, AgentPlan]
    hooks_events: dict[str, list[dict[str, Any]]]
    memory: dict[str, Any] | None
    rag: dict[str, Any] | None
    ask_timeout: int
    labels: dict[str, dict[str, Any]]
    policies: tuple[CompiledPolicy, ...]
    sandbox: dict[str, Any]
    trajectory: dict[str, Any]
    workflow: dict[str, Any] | None
    eval_spec: dict[str, Any] | None
    active_vendor_overlay: dict[str, Any]
    applied_plugins: tuple[str, ...]
    trace_fidelity: str
    degradation_warnings: tuple[str, ...] = ()
    exports: dict[str, Any] = field(default_factory=dict)
    deferred_features: tuple[str, ...] = ()
    runtime: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)
    telemetry: dict[str, Any] = field(default_factory=dict)
    identity: dict[str, Any] = field(default_factory=dict)
    guardrail_extensions: dict[str, Any] = field(default_factory=dict)
    platform_origins: dict[str, str | None] = field(default_factory=dict)
    reference_requirements: tuple[dict[str, Any], ...] = ()
    permission_requirements: tuple[dict[str, Any], ...] = ()
    evaluation_permission_requirements: tuple[dict[str, Any], ...] = ()

    @property
    def requires_runtime_bridge(self) -> bool:
        if self.builtins or self.functions or self.policies:
            return True
        if self.memory and self.memory.get("mount", "hybrid") in ("agentic", "hybrid"):
            return True
        if self.rag and self.rag.get("mount", "agentic") in ("agentic", "hybrid"):
            return True
        if any(d.strategy == "runtime_bridge" for d in self.delegations):
            return True
        if any(m.via_gateway for m in self.mcp_servers):
            return True
        return False


@dataclass(frozen=True)
class StagedBundle:
    """On-disk artifacts emitted by `HarnessAdapter.stage()` for static build or live run."""

    adapter_id: str
    agent_name: str
    bundle_dir: Path
    entrypoint_script: Path
    generated_files: tuple[Path, ...]
    launch_command: tuple[str, ...]
    env: dict[str, str]


# ── Runtime Events & Policy Decisions ───────────────────────────────────────

@dataclass(frozen=True)
class PolicyDecision:
    action: str  # allow | ask | deny | redirect | invoke_action | llm_self_examine
    reason: str = ""
    updated_args: dict[str, Any] | None = None
    label_updates: dict[str, str] = field(default_factory=dict)
    policy_name: str = ""


@dataclass(frozen=True)
class ExecutorEvent:
    kind: str  # text | reasoning | tool_call | tool_result | turn_complete | error
    text: str = ""
    tool_call_id: str = ""
    tool_name: str = ""
    tool_args: dict[str, Any] = field(default_factory=dict)
    tool_output: Any = None
    usage: dict[str, int] = field(default_factory=dict)
    subagent_trajectory: dict[str, Any] | None = None
