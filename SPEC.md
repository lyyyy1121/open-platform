# Agent Spec v2

An `agent.yaml` describes an Agent that the platform can create and run. The
authoring format separates component definitions, runtime requirements, and
platform-owned authority. This document specifies execution contracts; the
repository currently implements their **static** validation only.

## 1. Version, defaults and ownership

`spec_version: 2` and `name` are required. Other top-level fields are optional.
Names use snake_case; durations are positive strings such as `500ms`, `5s`, `4h`,
`30d`. Token counts are positive integers; percentages are strings such as `80%`.
No implicit conversion from milliseconds stored as an integer is performed.

| Block omitted | Meaning |
|---|---|
| `skills`, `tools`, `mcp`, `agents`, `memory`, `rag`, `uses` | No capability is added by this document |
| `model`, `harness` | Binding may be supplied by the platform; execution still requires resolution |
| `runtime`, `context`, `telemetry`, `sandbox` | No Agent-specific override; platform baselines remain in force |
| `guardrails`, `access` | No additional Agent policy; mandatory tenant policies still apply |
| `plugin`, `eval`, `workflow` | No export declaration, evaluation, or graph request |
| `io` | Use the platform's default chat input/output contract |

JSON Schema defaults are annotations. The validator materializes them only in
present blocks, with explicit nested defaults for routing, memory and context.
Normalization is idempotent and never writes to the source. Optional capability
absence must not disable tenant authorization, sandbox requirements or auditing.

Tenant identities/role bindings, authorization backends, mandatory audit stores,
deployment placement, schedules/event triggers and credential stores are platform
configuration. Agent YAML expresses requirements and local restrictions. It does
not grant itself privileges, choose its caller, or remove the platform baseline.

`${VAR}` is expanded only at an authorized deployment boundary from an explicit
allowlist of injected values. It must not read arbitrary host environment values.
Secrets use logical `credential_ref` / `cred_id` bindings. Their resolution and
authorization are platform admission checks, not schema validation.

## 2. Models and routing

`models.<key>` defines `name`, optional `connection`, `credential_ref`, and
`model_params`. `model.routing.primary` and every fallback reference these keys;
there is no magic `models.default` alias. `model.model_params` overrides the
selected model's defaults for routed Agent calls. Judges independently reference
named model definitions.

Common parameters include temperature, top_p, top_k, seed, output-token limit,
stop strings, penalties, reasoning effort/budget, and response format. Structured
output is `{type: json_schema, schema: {...}}`; text and JSON-object modes are
distinct. Provider-specific options live in `provider_options` and are checked
by the implementation's parameter schema. Unsupported parameters are errors
against a resolved descriptor; they must never be silently discarded.

Routing tries the primary, then ordered fallbacks whose `when` includes the
classified error: upstream_error, timeout, rate_limited, or context_overflow.
All candidates must satisfy `capability_filter.require` and effective parameters.
`retry.max_attempts` includes the first attempt and applies per candidate. Retry
uses capped exponential backoff, optional jitter and Retry-After, bounded by
`routing.total_timeout` (including waits). The next attempt must fit the remaining
deadline; retries never restart an entire Agent or replay completed tools.

After visible partial output or dispatched tool calls, v2's only routing policy
is `on_partial_response: fail`. Queueing belongs to platform job scheduling.
The runtime must recheck actual input/output capabilities and token budget for
every selected candidate, including a smaller-window fallback. Context overflow
does not justify sending the same oversized input to another unsuitable model.

## 3. Harness and runtime hooks

`harness` chooses the execution adapter, hermetic mode, state retention behavior,
adapter configuration and inner-loop iteration limit. It never implicitly
inherits from a parent Agent. `runtime.limits` sets whole-run timeout, model/tool
call counts, maximum parallel tool calls and optional cost ceiling. Platform
limits remain upper bounds; omitted limits inherit rather than mean unlimited.

Hooks are `{id, ref, subscribes?, mode?, priority?, timeout?, on_error?, config?}`.
`ref` resolves a registered/version-locked hook (packages are imported by `uses`).
Omitted subscriptions use the resolved package version's declared event set,
not all events of future versions. Events use one vocabulary shared by guardrails:
session.start/end/error, turn.start/end, user.prompt, model.pre/post, tool.pre/post.
Tool events may be narrowed with `:tool_name`.

The event envelope contains event/version, run/session/Agent identifiers, trusted
principal context, payload, timestamp, and cancellation/deadline information.
Observe hooks cannot modify payloads or decisions. Transform hooks return a typed
payload patch; they cannot return an authorization grant. Transform failures are
closed. Hooks execute by ascending priority, then declaration order. Package
configuration and supported event/mode declarations must validate before startup.

The runtime first checks the proposed action, applies permitted transforms, then
reauthorizes/rechecks the **final** payload before any effect. A denial cannot be
turned into a grant; denied-event observers receive a non-executable event.
Argument changes invalidate prior approvals. Retries of side-effecting hooks
require implementation-specific idempotency; v2 supplies no automatic hook retry.

## 4. Instructions, skills, tools and subagents

An instructions string is always literal text, even when ending in `.md`.
Use `{file: AGENTS.md}` for a contained file reference. Skill directories carry
SKILL.md; inline skills require content. Subagents use the same versioned schema
but have isolated resource roots and no implicit tool/skill inheritance. File
reference cycles and root escapes are rejected.

Tools define input `parameters` (JSON Schema), optional `result_schema`, and one
binding: callable, client, command, or http. The old `server` name becomes callable.
Irrelevant binding fields are rejected. Runtime errors use the envelope in
`schema/tool-result.schema.json`:

```json
{"ok": true, "output": {"items": []}}
```

Failure uses `{ok:false,error:{code,message,retryable}}`. `result_schema` validates
the successful `output`, not the envelope. Callable adapters wrap return values;
client bindings return the normalized envelope. Command tools receive the entire
argument object as UTF-8 JSON on stdin (`input_binding.mode: json_stdin`); args
are static argv entries, never an interpolated shell string. Exit zero decodes
stdout using output_binding (json by default, or text); nonzero, malformed JSON,
timeout and result-schema violations produce typed failures. Stderr is diagnostic.
HTTP tools declare POST/PUT/PATCH and JSON-body input. Non-success HTTP responses
become failures. Credential injection happens through the authorized host binding.

Automatic tool retry requires `idempotent: true`, a retryable error and a live
deadline. Tool execution, retries, cancellation and result capture are runtime
obligations; this repository does not invoke callables or commands.

MCP remains a connection slot for tools, resources and prompts. Platform fields
under `extensions['dev.agent-spec']` have typed allowed_tools, duration timeout
and proxy_mode. Other vendor extension namespaces remain open. MCP, local,
memory and RAG tools must share a collision-safe runtime identity mapping.

## 5. Memory and knowledge

`memory` and `rag` each accept either their single-instance object or
`{instances: {<name>: <single-instance-object-or-use>}}`. The two forms cannot be
mixed. Each named instance independently selects a provider, resource and policy;
there is no implicit default instance or inheritance between instances. Single
and named forms receive the same defaults and capability checks.

Single memory tools retain `memory_<operation>` names. Named memory tools use
`memory_<instance>_<operation>`. RAG uses `knowledge_search`/`knowledge_read` or
`knowledge_<instance>_search`/`knowledge_<instance>_read`. All generated names are
checked against explicit tools; collisions fail rather than silently overwrite.

Memory separates `provider`/logical `store`, `recall` mode (auto/tool/hybrid),
`write` mode (auto_extract/tool/readonly), and exposed model-facing `operations`
(recall/store/forget). Defaults in an enabled memory block are hybrid recall,
readonly writes, top_k 5, per_session scope and a recall tool only.

Readonly forbids mutating operations. Tool write requires store; tool/hybrid
recall requires recall. Auto recall and tool writing can coexist. Auto-extraction
may optionally coexist with explicitly declared mutation tools. Only actual
exposed operations reserve generated memory_* tool names. Developer CRUD rights
belong to access/platform policy, not the Agent's memory operation list.

Provider records share id, content, type, scope, subject, source, metadata,
created_at, updated_at, revision and optional expires_at. Trusted tenant/subject
bindings come from platform context. Updates use revision checks; retrieval,
management and migration preserve provenance and expiry. Session execution state
and pending tool calls are runtime state, not this long-term memory contract.

RAG sources use `{name, ref, description?, config?}`. A ref can identify a service,
collection or corpus; it does not require a physical index. Retrieval and source
reading belong to the provider. `mount` selects passive/agentic/hybrid use.

## 6. Context ownership and budgets

Context sources reference memory, rag.<source>, history, or tool_results. Named
instances use memory.<instance> and rag.<instance>.<source>; the shorthand is not
an alias for a named instance. An additional independent source uses a nonempty
`custom:<name>` ref, provider and optional config. Its trusted provider descriptor
is keyed `context_source:<provider>` and must support retrieve. Built-in source
references cannot carry replacement provider/config fields. Sources
must not redefine retrieval endpoints/credentials. Retrieval adapters produce
entries; context controls admission, allocation, deduplication and compression.
Platform-visible entries include stable identity, source, timestamps, provenance,
sensitivity and content. Unknown sensitivity defaults to exclusion. Sensitivity
labels come from trusted ingestion; authorization/sensitivity filtering precedes
deduplication or compression. Derived content retains the highest sensitivity of
its contributing entries. Sensitive details must not leak in excluded-entry logs.

For each selected model, let C be context capacity, O the reserved output tokens,
and M the safety margin (256 by default). Available input A = C - O - M. A percent
budget is a fraction of A; an integer budget B must not exceed A. Non-positive A
is an error. System instructions and tool schemas count toward B. At runtime
subtract fixed content F to obtain P = B - F. Conversation reservation is computed
from P; source quotas use the remaining pool. Percent quotas must sum to at most
100%; integer and mixed quotas must fit their pool. Spare capacity is distributed
by source priority, then declaration order. Static checks cannot know actual F;
runtime token accounting and a final fit check are mandatory.

Exact deduplication is the default. Semantic deduplication requires an explicit
provider. Conflict policy is mark/newest/source_priority. History summarization
and overflow compression require a declared compressor. Compression selects a
provider, strategy, timeout, failure behavior and protected spans; algorithmic
compression has no implicit vendor dependency. Entry compaction is configured
once through `entry_compaction`, separately from final assembly compression.

System instructions and tool-call/result structure remain protected. Tool calls
and their results form atomic groups: dropping a group must never leave dangling
calls or results. Protected spans that alone exceed budget cause failure, not
silent corruption. `return_original`/`passthrough` never bypass the final fit check.
If still oversized after the selected fallback, fail before the model request.

The harness descriptor must support platform context ownership. A closed harness
cannot claim that platform configuration controls invisible mid-turn context.
Exactly one implementation owns compaction for a given context; v1 harness-level
compaction must be migrated deliberately.

## 7. Guardrails and rule packages

Every rule/function/prompt policy requires explicit events. A rule's check being
true means its enforce action applies. False means no decision. Function policies
return a normalized decision (allow/ask/deny/redact/redirect plus typed patches,
reason and permitted label updates); failures default to deny. Prompt policies
require a named judge model and an enforce action applied to a positive
classification. Malformed/unknown classifications are failures, never an allow.

All applicable local/package policies participate. Deny overrides other decisions;
ask requires an approval bound to the final payload. Transformations execute in
priority/declaration order, followed by final authorization and deny/approval
checks. Rewrite cycles must be bounded and fail closed. Function label updates
are limited to set_labels and the declared label values. Observe hooks cannot
override the policy engine. External MCP tools require native interception or a
validated gateway; direct mode cannot bypass tool policies, filters or subscribed
tool lifecycle hooks.

Filters resolve registered implementations and can target user, model and tool
events. Retrieved entries enter the same typed context-admission pipeline; their
checks must occur before model exposure. Critical categories cannot be configured
to warn/allow and remain closed even when noncritical failures allow fail_open.
Blocking/redacting streaming filters buffer and inspect before emission;
`stream_first: true` is rejected. UTF-8 text chunk_size/context_size count Unicode
code points. Filters must retain enough boundary context for their declared
guarantees; buffered chunks are not released until the decision is complete.

Rule packages reuse `uses`/`plugin.exports`; Agent configuration references a
resolved package. A digest is integrity metadata, not a signature. Signature
metadata names digest, signature bundle and expected signer; cryptographic and
trust verification belongs to package admission. Tests, signing, publishing and
rollback occur in the package release service, never while merely saving an Agent.

## 8. Sandbox and Agent-local access

Sandbox provider is an implementation id; hosting mode and deployment placement
remain platform bindings. Providers declare whether a template is required.
Requirements express CPU, memory (Mi/Gi), GPU count, nested-container and persistent
workspace needs. Limits are requests bounded by tenant policy, not grants.
Daily counters require explicit agent/tenant accounting scope and platform-wide
aggregation; the platform defines time-zone/window semantics and concurrency-safe
accounting. Omitted limits inherit platform quotas.

Files use contained source and absolute sandbox target with readonly/readwrite
mode. Ports express protocol and private/public visibility requests; declaration
alone never exposes a port. Network defaults to deny when the block is present.
L3 host/port rules and L7 method/path rules require distinct capabilities; L7
matching requires a suitable proxy. Credential proxies reference cred_id; retrieval,
host matching and injection are authorized at execution time. Provider none cannot
enforce isolation rules. Platform admission rejects unsupported requests before run.

`access` holds Agent-local policy_ref, required_permissions and allow/deny
statements. Resources use self or self/* within the current Agent's resource
namespace. Tenant roles, memberships and backend configuration are external.
Effective grants must satisfy publisher authority, tenant boundaries and caller
identity; explicit deny prevails. Unmatched requests remain denied unless an
applicable platform policy grants them. Local YAML cannot widen a mandatory cap.

## 9. Telemetry, trajectory and audit

Telemetry separates traces, metrics, logs and ATIF trajectory. Exporters declare
id, provider, signals, configuration, endpoint/protocol where applicable,
credential reference, batching, retry and overflow policy. A provider must support
each selected signal. Trajectory encoding (JSON/JSONL), compression and destination
are separate choices. Different signals can use different or multiple exporters.

Histograms use increasing duration boundaries. Quantiles use numbers strictly
between 0 and 1. Dimensions and cardinality limits are validated by the backend;
trusted tenant/Agent resource attributes are injected by the platform. Agent-level
redaction cannot weaken tenant redaction. Retention requires backend enforcement.
Operational traces may be sampled; evaluation trajectories must be complete when
captured. Operational trace sampling does not sample metrics/logs or audit events.

Mandatory audit is platform-owned: config_change, permission_change, secret_read,
data_delete, approval_decision, policy_publish, bypass, audit_query. Agent YAML may
request additional_events or reference a stronger audit policy. It cannot turn
off mandatory events, replace the audit backend or shorten the retention floor.
Audit requires independent durable confirmation, authorized query, integrity
verification and immutable/tamper-evident retention. A platform must define which
protected operations fail when durable audit confirmation is unavailable. Normal
telemetry drop policies must never be reused for mandatory audit.

## 10. Evaluation and paired experiments

`eval` is inline or a contained suite file. It declares definition identity/version,
benchmark (local path or registered id/version/task_type), metrics, gates,
robustness and isolation. Default auto_run is manual. on_create schedules a
separate platform job; validation does not execute a benchmark. Each metric owns
one scorer reference/configuration, aggregation and direction. Reference-based
metrics declare reference_field. Judges reference models; scores have no competing
global correctness method. Quality, cost and latency gates all remain supported.
Gate numbers use the metric's unit (e.g. latency_ms uses milliseconds).

Evaluation snapshots resolved Agent configuration, models, provider descriptors,
packages, benchmark, scorers, seeds, perturbations and relevant environment
versions. Seeds do not promise deterministic remote model behavior. Partial,
failed or timed-out cases remain accounted for according to the scorer contract;
they cannot be silently removed to inflate quality. Evaluation runs use an isolated
workspace and honor platform constraints independently of variant configuration.

Experiments are offline, paired comparisons: every selected case runs on every
variant. sample_size counts independent case ids, not repeated runs. Variants use
recursive object overrides (arrays/scalars replace) against the full Agent spec;
every result is revalidated. Identity, imports, exports, access and evaluation
cannot be overridden by a variant. Optional single_factor requires exactly one
changed configuration path relative to baseline. This is not online traffic
assignment, and there is no ratios field.

The experiment names a baseline, comparison metrics, primary_metric, nonnegative
min_effect, significance method and gates. Positive improvement is oriented using
the primary metric's direction. Bootstrap resamples case ids jointly across paired
variants, keeping repeats clustered; t-tests use per-case paired differences.
Bayesian analysis names its statistical model and posterior threshold rather than
reusing alpha. Holm adjustment applies to the declared family of frequentist
comparisons. Gates are constraints, not additional implicit hypothesis searches.

Improvement must meet the declared statistical criterion and minimum practical
effect, and pass all gates. Missing data, degenerate intervals, insufficient
independent cases or an uncomputable criterion produce insufficient_evidence.
The output is pass/fail/insufficient_evidence with diagnostics. It never deploys
or merges a change; release decisions remain a separate platform operation.

## 11. Capability packages

`plugin` remains the Agent's export declaration: package name/version, metadata,
exports, typed inputs, explicit resource files and versioned dependencies.
Exports reference already-declared skills/tools/MCP/subagents/policies/hooks or
whole singleton blocks; memory/rag may instead export a list of named instances.
Definitions are not duplicated. Unselected capabilities
remain private. Packaging follows declared dependencies; prose/code dependencies
that cannot be resolved statically must be declared explicitly. Credentials,
session histories and stored memory are not implicitly bundled.

`uses` declares ref/version, optional integrity/namespace and typed `with` inputs.
It makes exports available but activates none. `as` supplies an identifier
namespace; without it, the last ref segment must itself be a valid identifier.
Duplicate namespaces fail. A trusted catalog resolves the exact requested version
and optional digest; it currently represents one resolved version per package ref.

### Explicit component selection

Supported destination slots accept `{use: <alias>/<kind>[/<export-name>]}` instead
of an inline definition. A selection cannot also contain provider/config/overrides:
the inline and selected forms are mutually exclusive. No dictionary merging or
implicit precedence is defined. Destinations are instructions, harness, context,
sandbox, memory/rag (whole block or individual instance), skills[], tools.functions[],
tools.builtins[], mcp.<local-name>, runtime.hooks[], guardrails.policies[] and agents[].
The selected kind and final definition must match the destination schema.

For example, `memory: {use: research/memory}` selects a whole export;
`memory.instances.personal: {use: research/memory/user}` selects one named instance;
`runtime.hooks: [{use: research/hooks/notify, as: finished}]` selects and renames a Hook.
For inline named list items, optional `as` changes only the local name/id, retaining
the referenced implementation. Builtins have no separate local-alias field;
MCP and named memory/RAG instances get local names from their destination map key.
Duplicate mounted names fail. Exported names must match their source identities.

Catalog package descriptors add `components`, a map keyed by kind or kind/name,
alongside exports, inputs_schema and bindings. Entries contain self-contained native
definitions. Selected components are copied, parameterized, inserted and revalidated
for both structure and cross-slot/capability constraints. Missing definitions are
unverified and fail strict validation; unknown/private exports or wrong kinds fail.
Metadata does not execute or attest an implementation.

This static path accepts inline, self-contained components. Package-relative files,
nested `use` selections and nested package imports require future bundle resolution
and are rejected when selected. They must never resolve against the consumer's root.
Local file-based definitions and package resource declarations remain available to
authors, but this validator does not fetch or materialize those exported resources.

### Public parameter bindings

`plugin.inputs` declares an object JSON Schema with named properties; undeclared
inputs are rejected. `additionalProperties` is false when omitted and cannot be
enabled. `plugin.bindings[]` contains `{input, target, path}`. Target is an exported
kind or kind/name; path is a JSON Pointer to an existing field of that component.
For example, `{input: recall_count, target: memory, path: /recall/top_k}` connects a
public integer input to the memory setting. No string interpolation or expression
evaluation is performed.

Each declared input needs at least one binding. Defaults on top-level input
properties are copied, then explicit `uses.with` values take precedence; the result
must satisfy the input schema. Missing optional inputs retain the component's base
value. Required inputs without defaults must be supplied by consumers. Authoring
validation permits unsupplied required inputs, but checks declarations and defaults.

Bindings replace existing values only, including canonical array indices; they
cannot create paths, append entries or overlap another binding's destination.
Private exports, unknown inputs and missing destination fields fail. Structural
identity, implementation selection, credential references, nested plugin/import
declarations and I/O/tool schemas are protected, including replacement of an
ancestor object that would change them. Provider-owned config data is typed by the
provider schema. Both input values and resulting component settings are validated;
a declared string input cannot populate an integer destination. Admission still
authorizes every resulting resource and operation independently of these bindings.

The builder generates a manifest from the source, and release tooling produces
immutable versioned artifacts. Target exporters produce Claude Code/DeepSeek/etc.
formats and reject unsupported translations. Packaging, fetching, execution and
publishing are future services; static catalog descriptors do not download code.

## 12. Extension points and Agent I/O

Core behavior enums (e.g. deny precedence or failure handling) remain closed.
Compression, deduplication and conflict resolution additionally accept
`custom:<strategy>` with an explicit provider. Catalog providers use the
compression:, dedupe: or context_conflict: prefix and must list the exact strategy
in their strategies metadata. Configurations validate against config_schema;
unknown providers are unverified, unsupported strategies fail, and unnamespaced
typos do not become extensions. Built-in exact dedupe and conflict strategies do
not accept unused provider/config fields. Implementing a new strategy is outside
the validator; registering its metadata need not change the core schema.

`io.input_schema` and `io.output_schema` optionally describe business JSON values.
Each is an embedded JSON Schema (object or boolean), checked structurally. Absent
directions retain the platform chat contract; no implicit text/object conversion
is defined. These schemas describe invocation inputs and final Agent output, not
individual model responses or tool envelopes. A future runtime validates business
input before Agent execution and final output before reporting success. Setting
model response_format alone does not fulfill the Agent output contract. An I/O
contract does not authorize its input to change Agent configuration or credentials.

## 13. Validation boundaries

1. Structural: versioned JSON Schema, types, enums, embedded schemas and units.
2. Semantic: explicit package selection/input binding, references, resource containment/cycles, default normalization,
   model fallback and context budgets, operation consistency, gates and variants.
3. Capability: supplied trusted implementation descriptors, configuration schemas,
   events, supported parameters, signals, strategies and isolation features.
4. Platform admission: identities, quotas, credentials, signature trust, package
   availability and deployment bindings. Not implemented here.
5. Runtime conformance: actual buffering, hooks, context fit, audit durability,
   resource enforcement, cancellation and result handling. Requires integration tests.

Unknown capability references are unverified warnings, failing --strict. Reference
descriptors exist solely to exercise contracts offline, not to advertise a working
runtime. Workflow remains optional/reserved and reports an unsupported execution
warning in v2. No automatic external-network lookups or plugin execution occur.
