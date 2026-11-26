---
name: deep-search
description: Search the web and arxiv for cited sources on a topic before synthesizing.
license: Apache-2.0
compatibility: claude-code>=2.1.400
user_invocable: true
model_invocable: true
metadata:
  source: bundled
x-harness:
  allowed-tools: [web_search, arxiv_search]
---

When asked to research a topic:
1. Use web_search for general context.
2. Use arxiv_search for academic papers.
3. Collect at least 3 sources before synthesizing.
4. Cite every claim with a source URL or arxiv id.
