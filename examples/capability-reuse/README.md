# Explicit capability reuse (offline contract example)

`producer/agent.yaml` exports its memory configuration and session-end hook.
`consumer/agent.yaml` selects those exports with `use`, binds one public input,
and configures independent memory/RAG instances and structured Agent I/O.

From the repository root:

```bash
python validator/agent_spec_validator.py --strict examples/minimal-agent/agent.yaml
python validator/agent_spec_validator.py --strict examples/capability-reuse/producer/agent.yaml
python validator/agent_spec_validator.py --strict --capabilities examples/capability-reuse/catalog.json examples/capability-reuse/consumer/agent.yaml
```

`catalog.json` is explicitly supplied fixture metadata, not a package registry or
downloaded executable. Its package components are copied from the producer. The
example integrity value hashes the producer YAML bytes for a reproducible fixture;
it does not certify an actual signed package. The custom source descriptor models
a proposed retrieval contract without implementing or contacting a ticket service.

`uses` alone activates nothing. `use: research/memory` selects the singleton
export; `use: research/hooks/notify` selects a named export. The public
`recall_count` input replaces only the declared `/recall/top_k` field. The local
`project` memory remains independent. `as` on the Hook chooses its local instance
name. No dictionary merge, arbitrary expression evaluation or host environment
lookup occurs.

The catalog currently contains self-contained inline components. Package-relative
files and nested imports are rejected at selection time until a future resolver
can provide isolated bundle roots and resolved dependencies. They are never
interpreted relative to the consumer's directory.
