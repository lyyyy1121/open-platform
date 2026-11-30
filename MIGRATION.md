# Migrating Agent Spec v1 to v2

Version 2 makes breaking authoring changes. Existing v1 documents still validate
through the frozen v1 validator and schemas, with **legacy conformance semantics**.
V1 success does not claim v2 guarantees. The current root schema is v2; the v1
schemas live in an isolated registry under schema/v1 to avoid URI collisions.

The migration CLI is deliberately conservative. It never overwrites the source or
an existing destination, and output must be beside the source to preserve relative
resource paths. Unsupported/ambiguous conversions fail without writing a partial
document. Referenced bundles must be migrated as coordinated artifacts.

```bash
python validator/migrate_spec.py ./agent.yaml --output ./agent.v2.yaml
python validator/agent_spec_validator.py ./agent.v2.yaml --capabilities /trusted/catalog.json --strict
```

| v1 | v2 | Conversion |
|---|---|---|
| spec_version: 1 | spec_version: 2 | Explicit version change |
| model definition | models.<key> plus model.routing.primary | Automated when identity/connection/parameters are unambiguous |
| reasoning_effort, max_completion_tokens, extra | model_params.reasoning_effort, max_output_tokens, provider_options | Automated; resolved adapter still validates support |
| models.default | Ordinary named models with explicit primary | Manual conflict resolution |
| auth, modality/context declarations | Credential bindings and trusted capability metadata | Manual; no credential extraction or guessed model capabilities |
| fallback_models | routing.fallback with triggers, retry and total timeout | Manual policy decision |
| harness.timeout seconds | runtime.limits.timeout duration | Automated |
| harness.retry / compaction | model routing retry / context ownership | Manual to avoid silently changing the scope |
| instructions ending in .md | instructions.file | Automated preserving v1 interpretation; other strings stay literal |
| memory.mount/write_policy/top_k | recall/write/operations | Automated preserving legacy write behavior explicitly |
| rag.sources[].index | rag.sources[].ref | Automated |
| function runtime server | callable | Automated |
| command/http tools | Explicit input_binding and output contract | Manual because v1 did not define argument transport |
| tool retry | Retry with explicit idempotency | Manual |
| guardrail triggers | Unified lifecycle event names | Automated for explicit triggers; ambiguous policies fail validation |
| trajectory jsonl/jsonl.zstd | telemetry.trajectory plus local exporter if path exists | Automated |
| trajectory file/otel-logs | Typed exporter configuration | Manual destination/encoding choice |
| sandbox none | provider: none | Automated only without other isolation settings |
| Other sandbox definitions | Provider/template/network/resource/credential contracts | Manual |
| plugin manifest | Native plugin exports + generated distribution manifest | Manual export selection |
| uses strings/override | Versioned refs, typed inputs, explicit namespace | Manual dependency resolution |
| eval dataset/evaluators/gates | benchmark/metrics/scorers/gates | Manual scorer and aggregation mapping; quality/cost gates must not be discarded |

Do not mechanically rename identity to access without narrowing its authority.
Tenant roles, grants and backend credentials remain platform-managed. Similarly,
mandatory audit backend/retention configuration does not move into Agent YAML.

The former example plugin.json was removed: v2's plugin block is the source export
declaration, and an actual package builder will generate a manifest. The new
reference example intentionally uses offline reference descriptors rather than
asserting compatibility with live vendor implementations. Production migration
requires trusted descriptor bindings, deployment admission and runtime testing.

Within the unmerged v2 proposal, imports now require explicit selections such as
`memory: {use: research/memory}` or `runtime.hooks: [{use: research/hooks/notify}]`.
Listing a package in uses no longer reserves or mounts all exported names. Catalog
exports without component definitions remain usable dependency metadata but cannot
resolve a selected component under strict validation. Package inputs must declare
their target/path bindings; arbitrary overrides are not supported.

Existing single memory/RAG objects retain their meaning and generated tool names.
Moving to instances changes context refs and generated tool names explicitly; update
tool allowlists and policies accordingly. The optional io block requires no change
to existing chat Agents. See examples/capability-reuse for producer and consumer YAML.
