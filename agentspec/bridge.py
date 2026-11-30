"""HarnessBridge: Local Reverse MCP Gateway + Lifecycle Hook IPC Server + Memory/RAG Providers."""

from __future__ import annotations

import importlib
import importlib.util
import hashlib
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry
import json
import secrets
import subprocess
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .guardrails import GuardrailEngine
from .types import AgentPlan, PolicyDecision


class InMemoryStoreProvider:
    """Default lightweight MemoryProvider (`builtin` / `mem0` local fallback) for Envelope + MCP."""

    def __init__(self) -> None:
        self._items: list[str] = []

    def recall(self, query: str, top_k: int = 5) -> list[str]:
        q_words = set(query.lower().split())
        if not q_words:
            return self._items[-top_k:]
        scored = sorted(self._items, key=lambda it: len(q_words.intersection(it.lower().split())), reverse=True)
        return scored[:top_k]

    def store(self, content: str) -> str:
        self._items.append(content)
        return f"stored ({len(self._items)} items)"

    def forget(self, query: str) -> str:
        before = len(self._items)
        self._items = [it for it in self._items if query.lower() not in it.lower()]
        return f"removed {before - len(self._items)} item(s)"


class LocalCorpusRagProvider:
    """Default lightweight RagProvider supporting RBAC principal passthrough."""

    def __init__(self, sources: list[dict[str, Any]]) -> None:
        self._sources = sources
        self._docs: dict[str, str] = {
            s["name"]: f"[{s['name']}] Indexed knowledge source `{s['index']}` ({s.get('description', 'enterprise corpus')})."
            for s in sources
        }

    def retrieve(self, query: str, principal: str | None = None, top_k: int = 5) -> list[dict[str, str]]:
        actor_tag = principal or "anonymous"
        return [
            {"source": name, "acl_principal": actor_tag, "snippet": f"{body} Matched query: {query!r}"}
            for name, body in list(self._docs.items())[:top_k]
        ]


class HarnessBridge:
    """Single host-side bridge serving MCP JSON-RPC (`/mcp`) and Native Tool Hooks (`/hooks/evaluate`)."""

    def __init__(
        self,
        plan: AgentPlan,
        guardrails: GuardrailEngine,
        *,
        memory_provider: InMemoryStoreProvider | None = None,
        rag_provider: LocalCorpusRagProvider | None = None,
        subagent_runner: Callable[[str, str], tuple[str, dict[str, Any]]] | None = None,
        principal: str | None = None,
        mock_execution: bool = False,
    ) -> None:
        self.plan = plan
        self.guardrails = guardrails
        self._mock_execution = mock_execution
        if not mock_execution:
            if any(m.via_gateway for m in plan.mcp_servers):
                raise ValueError("external MCP gateway forwarding is not implemented")
            if plan.memory and memory_provider is None:
                if plan.memory.get("provider") != "builtin" or plan.memory.get("config") or plan.memory.get("scopes", ["per_session"]) != ["per_session"]:
                    raise ValueError("configured memory provider/scope requires an explicit provider binding")
            if plan.rag and rag_provider is None:
                raise ValueError("configured RAG requires an explicit provider binding")
        self.memory = memory_provider if memory_provider is not None else (InMemoryStoreProvider() if plan.memory else None)
        self.rag = rag_provider if rag_provider is not None else (
            LocalCorpusRagProvider(list(plan.rag.get("sources") or [])) if plan.rag and mock_execution else None
        )
        self._subagent_runner = subagent_runner
        self._principal = principal
        self.auth_token = secrets.token_hex(16)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.audit_log: list[dict[str, Any]] = []

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("HarnessBridge has not been started")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"

    @property
    def hook_url(self) -> str:
        return f"{self.base_url}/hooks/evaluate"

    def start(self) -> None:
        bridge = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *_args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                tok = self.headers.get("Authorization", "")
                if tok != f"Bearer {bridge.auth_token}":
                    self._send_json(401, {"error": "unauthorized"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path == "/hooks/evaluate":
                    resp = bridge.handle_hook_ipc(payload)
                    self._send_json(200, resp)
                elif self.path == "/mcp":
                    resp = bridge.handle_mcp_rpc(payload)
                    self._send_json(200, resp)
                else:
                    self._send_json(404, {"error": "not found"})

            def _send_json(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def tool_schemas(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        if self.memory and self.plan.memory and self.plan.memory.get("mount", "hybrid") in ("agentic", "hybrid"):
            tools.extend(
                [
                    {
                        "name": "memory_recall",
                        "description": "Recall relevant episodic/user memories.",
                        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                    },
                    {
                        "name": "memory_store",
                        "description": "Persist a durable fact or preference to memory.",
                        "inputSchema": {"type": "object", "properties": {"content": {"type": "string"}}, "required": ["content"]},
                    },
                    {
                        "name": "memory_forget",
                        "description": "Delete matching entries from memory.",
                        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                    },
                ]
            )
        if self.rag and self.plan.rag and self.plan.rag.get("mount", "agentic") in ("agentic", "hybrid"):
            tools.extend(
                [
                    {
                        "name": "knowledge_search",
                        "description": "Search RBAC-filtered enterprise knowledge corpora.",
                        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                    },
                    {
                        "name": "knowledge_read",
                        "description": "Read full content of a knowledge source.",
                        "inputSchema": {"type": "object", "properties": {"source": {"type": "string"}}, "required": ["source"]},
                    },
                ]
            )
        for b in self.plan.builtins:
            tools.append(
                {
                    "name": b["name"],
                    "description": f"Platform builtin tool `{b['name']}`.",
                    "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
                }
            )
        for fn in self.plan.functions:
            tools.append({"name": fn.name, "description": fn.description, "inputSchema": fn.parameters})
        for deleg in self.plan.delegations:
            if deleg.strategy == "runtime_bridge":
                tools.append(
                    {
                        "name": deleg.name,
                        "description": deleg.plan.description or f"Delegate task to isolated `{deleg.plan.adapter_id}` sub-agent `{deleg.name}`.",
                        "inputSchema": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]},
                    }
                )
        if self.plan.memory and self.plan.memory.get("write_policy") == "readonly":
            tools = [t for t in tools if t["name"] not in {"memory_store", "memory_forget"}]
        return tools

    def call_tool(self, name: str, args: dict[str, Any]) -> tuple[PolicyDecision, Any, dict[str, Any] | None]:
        """Gate tool call through GuardrailEngine, execute, and gate tool result."""
        schema = next((t["inputSchema"] for t in self.tool_schemas() if t["name"] == name), None)
        if schema is None:
            return PolicyDecision(action="deny", reason="Tool is not available"), {"error": "Tool is not available"}, None
        try:
            Draft202012Validator.check_schema(schema)
            Draft202012Validator(schema, registry=Registry()).validate(args)
        except Exception:
            return PolicyDecision(action="deny", reason="Invalid tool arguments"), {"error": "Invalid tool arguments"}, None
        pre = self.guardrails.evaluate("tool_call", tool_name=name, args=args)
        self.audit_log.append({"phase": "tool_call", "tool": name, "decision": pre.action, "args": args})
        if pre.action in ("deny", "ask"):
            return pre, {"error": pre.reason or f"Blocked by policy ({pre.action})"}, None

        effective_args = pre.updated_args if (pre.action == "redirect" and pre.updated_args) else dict(args)
        try:
            Draft202012Validator(schema, registry=Registry()).validate(effective_args)
        except Exception:
            return PolicyDecision(action="deny", reason="Invalid redirected arguments"), {"error": "Invalid redirected arguments"}, None
        child_traj: dict[str, Any] | None = None

        try:
            # Dispatch
            if name == "memory_recall" and self.memory:
                output: Any = self.memory.recall(str(effective_args.get("query", "")), top_k=int((self.plan.memory or {}).get("top_k", 5)))
            elif name == "memory_store" and self.memory:
                output = self.memory.store(str(effective_args.get("content", "")))
            elif name == "memory_forget" and self.memory:
                output = self.memory.forget(str(effective_args.get("query", "")))
            elif name == "knowledge_search" and self.rag:
                output = self.rag.retrieve(
                    str(effective_args.get("query", "")),
                    principal=self._principal,
                    top_k=int((self.plan.rag or {}).get("top_k", 8)),
                )
            elif name == "knowledge_read" and self.rag:
                output = self.rag.retrieve(str(effective_args.get("source", "")), principal=self._principal, top_k=1)
            elif any(d.name == name and d.strategy == "runtime_bridge" for d in self.plan.delegations):
                if self._subagent_runner is not None:
                    summary, child_traj = self._subagent_runner(name, str(effective_args.get("task", "")))
                    output = summary
                else:
                    raise ValueError("sub-agent runner is not bound")
            else:
                output = self._execute_function_or_builtin(name, effective_args)

        except Exception as exc:
            failure = PolicyDecision(action="deny", reason=f"Tool execution failed ({type(exc).__name__})")
            return failure, {"error": failure.reason}, child_traj

        post = self.guardrails.evaluate("tool_result", tool_name=name, args=effective_args, result=output)
        if post.action not in ("allow",):
            return post, {"error": post.reason or "Tool output suppressed by policy"}, child_traj
        return pre, output, child_traj

    def _execute_function_or_builtin(self, name: str, args: dict[str, Any]) -> Any:
        if self._mock_execution:
            return {"tool": name, "status": "mock", "effective_args": args}
        fn = next((f for f in self.plan.functions if f.name == name), None)
        if fn is None:
            raise ValueError("builtin executor is not registered")
        if fn.timeout is not None:
            raise ValueError("callable timeout requires an isolated worker")
        if fn.runtime != "server" or not fn.callable_ref:
            raise ValueError("tool runtime is not implemented")
        if fn.callable_ref.startswith(("./", "../")):
            rel, sep, attr = fn.callable_ref.partition(":")
            if not sep or fn.source_root is None:
                raise ValueError("file callable requires an owning package and symbol")
            root = fn.source_root.resolve()
            path = (root / rel).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("invalid callable path")
            module_name = "_agentspec_tool_" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                raise ValueError("cannot load callable")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        else:
            mod_name, sep, attr = fn.callable_ref.rpartition(".")
            if not sep:
                raise ValueError("invalid callable reference")
            mod = importlib.import_module(mod_name)
        return getattr(mod, attr)(**args)

    def handle_mcp_rpc(self, req: dict[str, Any]) -> dict[str, Any]:
        rpc_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "agentspec-bridge", "version": "0.1.0"},
                },
            }
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": self.tool_schemas()}}
        if method == "tools/call":
            tname = str(params.get("name", ""))
            targs = dict(params.get("arguments") or {})
            dec, out, _child = self.call_tool(tname, targs)
            is_err = dec.action in ("deny", "ask")
            text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": is_err},
            }
        return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": f"Unknown method {method}"}}

    def handle_hook_ipc(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Handle `PreToolUse` / `PostToolUse` / `UserPromptSubmit` callbacks from native harness shims."""
        phase = str(payload.get("phase", "tool_call"))
        tool_name = payload.get("tool_name")
        args = dict(payload.get("tool_input") or payload.get("args") or {})
        result = payload.get("tool_response")
        text = str(payload.get("prompt", ""))
        dec = self.guardrails.evaluate(phase, tool_name=tool_name, args=args, result=result, text=text)
        self.audit_log.append({"phase": phase, "tool": tool_name, "decision": dec.action, "source": "native_hook"})
        return {
            "action": dec.action,
            "reason": dec.reason,
            "updated_args": dec.updated_args,
            "policy_name": dec.policy_name,
        }
