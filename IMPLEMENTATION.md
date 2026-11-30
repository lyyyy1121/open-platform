# Implementation boundaries and interfaces

## Implemented in this repository

The CLI dispatches spec_version 1 to frozen legacy schemas/validation and version 2
to the modular schemas and v2 validator. Structural errors stop semantic traversal
of the malformed block. Valid v2 input is normalized without modifying the source.
Explicit package components are selected from supplied descriptors, bound to typed
public inputs and revalidated before normalization. Cross-block checks and
explicitly supplied capability metadata are then evaluated.
Tests cover legacy compatibility, v2 examples, migration, CLI exits, schemas and
semantic/capability failure boundaries. No user code is imported or executed.

```mermaid
flowchart LR
  YAML[agent.yaml] --> VERSION[Version dispatch]
  VERSION --> V1[Frozen v1 validation]
  VERSION --> SHAPE[v2 structural validation]
  SHAPE --> SELECT[Explicit use selection and input binding]
  SELECT --> RECHECK[Resolved structural validation]
  RECHECK --> NORM[Defaults in present blocks]
  NORM --> SEM[References and cross-block constraints]
  CATALOG[Explicit trusted capability catalog] --> CAP[Capability checks]
  SEM --> CAP
  CAP --> REPORT[Static report and optional normalized YAML]
```

`validator/capabilities.py` provides offline reference contracts. Production
metadata is passed using --capabilities and validated with
`schema/capabilities.schema.json`. It may describe models, harnesses, providers,
hooks, filters, tools, scorers, statistical models, packages and benchmarks.
Descriptor config/parameter/input schemas are themselves validated as JSON Schema.
Agent-supplied bundles cannot silently supply their own authority/capability catalog.

`validator/component_refs.py` performs in-memory selection only. It copies immutable
descriptor definitions, validates declared JSON Pointer replacements and preserves
local namespace/instance isolation. A dependency never implicitly mounts its exports.
It does not fetch artifacts, execute callbacks or resolve package file resources;
missing definitions cannot pass strict validation. Named memory/RAG instances,
custom context providers/strategies and optional Agent I/O are schema contracts.
They add no service implementation to this repository.

## Proposed platform interfaces (not implemented)

| Interface | Contract |
|---|---|
| BundleBuilder.build(spec, root) -> Bundle | Resolve exports/resources and declared dependencies; generate manifest and content digest |
| PackageResolver.resolve(ref, version, integrity) -> ResolvedPackage | Fetch immutable artifact, validate integrity and signature trust, resolve dependency lock |
| AgentCompiler.compile(spec, packages, catalog) -> AgentPlan | Normalize, resolve references, bind names and capabilities; preserve provenance |
| Admission.check(plan, principal, tenant) -> AdmittedPlan | Authorize resources/credentials, enforce tenant quotas/policies, bind deployment services |
| ComponentAdapter.validate(definition, context) | Type-specific configuration and capability checks |
| ComponentAdapter.mount(definition, context) -> MountedComponent | Scoped registration and resource acquisition, with close() cleanup |
| AgentRuntime.start(admitted_plan, run_context) -> AgentInstance | Start ordered dependencies, apply runtime controls and track lifecycle |

The compiler's AgentPlan contains resolved component identities/versions, provider
bindings, typed input configuration, model routing, context policy, tool bindings,
guardrail events, resource requirements and telemetry/evaluation requirements.
It is not a mutable merge of YAML dictionaries. Imported singleton configuration
requires explicit binding; model/provider selection remains attributable.

The mount context supplies cancellation/deadline, scoped registries and authorized
service references. It never supplies unbounded ambient host credentials. A failed
startup unwinds completed registrations in reverse dependency order. Shutdown
closes scoped resources; active runs retain their resolved artifact snapshot.

A shared lifecycle does not replace type-specific interfaces:

```text
Tool.invoke(arguments, context) -> ToolResult
Memory.recall(query, scope), store(items, scope), forget(selector, scope)
Retriever.retrieve(query, sources, principal) -> ContextEntry[]
Compressor.compress(entries, budget, protected_spans) -> CompressionResult
Filter.inspect(event, payload, context) -> FilterDecision
Scorer.evaluate(case, output, trajectory) -> MetricResult
Exporter.emit(signal, batch, context) -> DeliveryReceipt
```

## Runtime execution obligations

```mermaid
flowchart TD
  REQUEST[Request and trusted caller context] --> ADMIT[Platform authorization and budgets]
  ADMIT --> ASSEMBLE[Authorized retrieval, context assembly, final token fit]
  ASSEMBLE --> MODEL[Route model request within total deadline]
  MODEL --> PROPOSE[Proposed tool call]
  PROPOSE --> CHECK[Initial policy check]
  CHECK --> TRANSFORM[Permitted transforms]
  TRANSFORM --> FINAL[Final authorization, parameter validation and guardrails]
  FINAL --> EXEC[Execute typed tool binding]
  EXEC --> RESULT[Normalize and inspect result]
  RESULT --> MODEL
  MODEL --> FILTER[Buffer and inspect final output]
  FILTER --> RESPONSE[Response]
```

The runtime independently enforces admission policies, counts/cancels work,
distinguishes model retries from tool retries, prevents partial-response replay,
tracks final context size for every fallback, and buffers output before blocking
filters release it. Mandatory auditing has a separate durable path and cannot use
ordinary telemetry drop queues. Evaluation uses isolated runs and snapshots every
resolved dependency. Experiments yield decisions, never automatic deployment.

The static test suite cannot demonstrate those guarantees. Future runtime
integration tests must cover rejected transformed arguments, approval invalidation,
streaming boundary detection, audit-store failure, oversized protected context,
partial startup cleanup, cancellation, sandbox quotas and idempotent execution.

## Future target exporters

An exporter translates the platform's native capability package into a target's
manifest/layout. It reports unsupported components and required configuration;
it must not silently drop policies or claim lossless translation. The authoring
`plugin` block is independent of third-party manifest formats. Claude Code bundle
distribution and DeepSeek service/lifecycle registration are useful references,
not implemented runtime integrations in this repository.

Relevant primary references:

- [Claude Code plugin overview](https://code.claude.com/docs/en/plugins/overview)
- [DeepSeek plugin lifecycle](https://deepseek-harness.github.io/deepseek-harness/develop/basic/)
- [OpenTelemetry signals](https://opentelemetry.io/docs/concepts/signals/)
- [OpenTelemetry metric data model](https://opentelemetry.io/docs/specs/otel/metrics/data-model/)
- [Signature and signer verification](https://docs.sigstore.dev/cosign/verifying/verify/)
- [Paired bootstrap semantics](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.bootstrap.html)
