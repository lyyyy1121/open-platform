---
name: diff-audit
description: Inspect changed files against the base branch `${config.default_branch}` and flag security or concurrency regressions.
user_invocable: true
model_invocable: true
---

Before approving any code change against `${config.default_branch}`:
1. Inspect modified files and call `knowledge_search` for architectural rules.
2. Verify no secrets or unsafe shell patterns were introduced.
3. Summarize findings with file and line references.
