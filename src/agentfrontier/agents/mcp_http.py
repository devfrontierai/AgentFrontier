"""Streamable HTTP Model Context Protocol (MCP) server for AgentFrontier.

Exposes generalized, domain-independent AgentFrontier tools over ``POST /mcp`` (JSON-RPC 2.0):
  - ``list_sources``
  - ``list_datasets``
  - ``describe_dataset``
  - ``sample_rows``
  - ``generate_sql``
  - ``run_query``

Works across any number of registered :class:`ConnectionConfig` data sources with optional
Microsoft Entra ID / multi-auth validation, :class:`GovernedSession` / :class:`GovernedSessionSQL`
policy enforcement, :class:`SemanticCache`, and per-call diagnostics.
"""

import json
import os
import time
from typing import Any

from ..cache import MemoryCacheStore, SemanticCache
from ..errors import AgentFrontierError
from ..model import ConnectionConfig
from .auth import AuthenticatedIdentity, MCPAuthConfig, MCPAuthenticator
from .tools import AgentTool, DataSourceToolkit


class AgentFrontierMCPHandler:
    """Domain-independent MCP JSON-RPC 2.0 request handler backed by AgentFrontier."""

    def __init__(
        self,
        af: Any,
        connections: list[ConnectionConfig],
        server_name: str = "agentfrontier-mcp",
        governance: Any = None,
        semantic_cache: SemanticCache | None = None,
    ):
        self.af = af
        self.server_name = server_name
        self.governance = governance if governance is not None else getattr(af, "governance", None)
        self.semantic_cache = semantic_cache or getattr(af, "semantic_cache", None) or SemanticCache(MemoryCacheStore())
        self.toolkits: dict[str, DataSourceToolkit] = {}
        for c in connections:
            if hasattr(af, "knowledge_graph"):
                af.knowledge_graph(c, build=True)
            tk = DataSourceToolkit(
                af,
                c,
                governance=self.governance,
                semantic_cache=self.semantic_cache,
            )
            self.toolkits[tk.source_name] = tk
        self.tools: dict[str, AgentTool] = self._build_generalized_tools()

    def _get_toolkit(self, source: str | None = None) -> DataSourceToolkit:
        if not self.toolkits:
            raise AgentFrontierError.invalid_config("No data sources registered on AgentFrontierMCPHandler")
        if not source:
            if len(self.toolkits) == 1:
                return next(iter(self.toolkits.values()))
            raise AgentFrontierError.invalid_config(
                f"Parameter 'source' is required. Available sources: {', '.join(self.toolkits.keys())}"
            )
        tk = self.toolkits.get(source)
        if tk is None:
            raise AgentFrontierError.invalid_config(
                f"Unknown source {source!r}. Available sources: {', '.join(self.toolkits.keys())}"
            )
        return tk

    def _list_sources(self) -> dict[str, Any]:
        return {
            "sources": [
                {"id": name, "type": tk.connection.type}
                for name, tk in self.toolkits.items()
            ]
        }

    def _list_datasets(self, source: str = "", filter: str = "") -> dict[str, Any]:
        tk = self._get_toolkit(source or None)
        res = tk.list_datasets(filter=filter)
        if filter and isinstance(res, dict) and not res.get("datasets"):
            fallback = tk.list_datasets(filter="")
            if isinstance(fallback, dict) and fallback.get("datasets"):
                fallback["requested_filter"] = filter
                fallback["filter_fallback"] = True
                return fallback
        return res

    def _describe_dataset(self, name: str, source: str = "") -> dict[str, Any]:
        return self._get_toolkit(source or None).describe_dataset(name=name)

    def _sample_rows(self, name: str, limit: int = 10, source: str = "") -> dict[str, Any]:
        return self._get_toolkit(source or None).sample_rows(name=name, limit=limit)

    def _generate_sql(self, question: str, source: str = "", limit: int = 100) -> dict[str, Any]:
        return self._get_toolkit(source or None).generate_sql(question=question, limit=limit)

    def _run_query(self, sql: str, source: str = "", max_rows: int = 50, scope: str = "") -> dict[str, Any]:
        return self._get_toolkit(source or None).run_query(sql=sql, max_rows=max_rows, scope=scope)

    def _build_generalized_tools(self) -> dict[str, AgentTool]:
        sources_hint = ", ".join(self.toolkits.keys())
        return {
            "list_sources": AgentTool(
                name="list_sources",
                description="List all data sources registered in AgentFrontier.",
                fn=self._list_sources,
                parameters={},
            ),
            "list_datasets": AgentTool(
                name="list_datasets",
                description=f"List tables/datasets in a data source ({sources_hint}).",
                fn=self._list_datasets,
                parameters={
                    "source": {"type": "string", "description": f"Source ID ({sources_hint})"},
                    "filter": {"type": "string", "description": "Optional substring filter; leave empty '' to list all tables."},
                },
            ),
            "describe_dataset": AgentTool(
                name="describe_dataset",
                description=f"Describe columns and keys of a dataset in a data source ({sources_hint}).",
                fn=self._describe_dataset,
                parameters={
                    "source": {"type": "string", "description": f"Source ID ({sources_hint})"},
                    "name": {"type": "string"},
                },
            ),
            "sample_rows": AgentTool(
                name="sample_rows",
                description=f"Fetch sample rows from a dataset in a data source ({sources_hint}).",
                fn=self._sample_rows,
                parameters={
                    "source": {"type": "string", "description": f"Source ID ({sources_hint})"},
                    "name": {"type": "string"},
                    "limit": {"type": "integer"},
                },
            ),
            "generate_sql": AgentTool(
                name="generate_sql",
                description=(
                    f"Generate a governed, policy-rewritten read-only SQL query from an English question "
                    f"using AgentFrontier's Metadata Knowledge Graph and GovernedSessionSQL ({sources_hint})."
                ),
                fn=self._generate_sql,
                parameters={
                    "source": {"type": "string", "description": f"Source ID ({sources_hint})"},
                    "question": {"type": "string"},
                    "limit": {"type": "integer"},
                },
            ),
            "run_query": AgentTool(
                name="run_query",
                description=f"Execute a read-only SQL query against a data source ({sources_hint}).",
                fn=self._run_query,
                parameters={
                    "source": {"type": "string", "description": f"Source ID ({sources_hint})"},
                    "sql": {"type": "string"},
                    "max_rows": {"type": "integer"},
                },
            ),
        }

    def tool_definitions(self) -> list[dict[str, Any]]:
        required_map = {
            "list_sources": [],
            "list_datasets": ["source"] if len(self.toolkits) > 1 else [],
            "describe_dataset": ["source", "name"] if len(self.toolkits) > 1 else ["name"],
            "sample_rows": ["source", "name"] if len(self.toolkits) > 1 else ["name"],
            "generate_sql": ["source", "question"] if len(self.toolkits) > 1 else ["question"],
            "run_query": ["source", "sql"] if len(self.toolkits) > 1 else ["sql"],
        }
        defs: list[dict[str, Any]] = []
        for t in self.tools.values():
            schema: dict[str, Any] = {"type": "object", "properties": t.parameters}
            req = required_map.get(t.name, [])
            if req:
                schema["required"] = req
            defs.append({
                "name": t.name,
                "description": t.description,
                "inputSchema": schema,
            })
        return defs

    def handle_jsonrpc(
        self,
        payload: dict[str, Any] | list[Any],
        identity: AuthenticatedIdentity | None = None,
    ) -> tuple[int, dict[str, Any] | list[Any] | None]:
        if isinstance(payload, list):
            responses = []
            for item in payload:
                _, res = self._handle_one(item, identity=identity)
                if res is not None:
                    responses.append(res)
            return (200, responses) if responses else (202, None)
        return self._handle_one(payload, identity=identity)

    def _handle_one(
        self,
        req: dict[str, Any],
        identity: AuthenticatedIdentity | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if req_id is None and method.startswith("notifications/"):
            return 202, None

        if method == "initialize":
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.server_name, "version": "0.4.0"},
                },
            }

        if method == "ping":
            return 200, {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self.tool_definitions()},
            }

        if method == "tools/call":
            t0 = time.perf_counter()
            name = params.get("name", "")
            arguments = params.get("arguments") or {}
            tool = self.tools.get(name)
            if tool is None:
                return 200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": f"Unknown tool: {name}"})}],
                        "isError": True,
                    },
                }
            try:
                out = tool.invoke(**arguments)
                if isinstance(out, dict):
                    diag = dict(out.get("diagnostics") or {})
                    diag.setdefault("execution_path", "deterministic_api")
                    diag.setdefault("llm_used", False)
                    diag.setdefault("elapsed_ms", int((time.perf_counter() - t0) * 1000))
                    if identity is not None:
                        diag["auth"] = identity.to_diagnostics()
                    out["diagnostics"] = diag
                return 200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(out, default=str)}],
                        "isError": False,
                    },
                }
            except Exception as exc:  # noqa: BLE001
                return 200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                        "isError": True,
                    },
                }

        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def create_mcp_fastapi_app(
    af: Any,
    connections: list[ConnectionConfig],
    server_name: str = "agentfrontier-mcp",
    auth_config: MCPAuthConfig | None = None,
    governance: Any = None,
    semantic_cache: SemanticCache | None = None,
):
    """Build a FastAPI app exposing ``POST /mcp`` and ``GET /health`` with auth, governance & cache."""
    from fastapi import FastAPI, Request, Response

    cfg = auth_config or MCPAuthConfig()
    authenticator = MCPAuthenticator(cfg)
    handler = AgentFrontierMCPHandler(
        af,
        connections,
        server_name=server_name,
        governance=governance,
        semantic_cache=semantic_cache,
    )
    mcp_app = FastAPI(title=server_name)

    @mcp_app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "server": server_name,
            "auth_mode": cfg.mode,
            "environment": cfg.environment,
            "governance_enabled": handler.governance is not None,
            "semantic_cache_enabled": handler.semantic_cache is not None,
            "sources": list(handler.toolkits.keys()),
            "tools": list(handler.tools.keys()),
        }

    @mcp_app.post("/mcp")
    async def mcp_endpoint(request: Request) -> Response:
        try:
            identity = authenticator.authenticate(request.headers)
        except AgentFrontierError as exc:
            if (
                os.environ.get("MCP_ALLOW_UNCONFIGURED_BRIDGE", "false").lower() == "true"
                and not request.headers.get("x-api-key")
            ):
                from .auth import AuthenticatedIdentity

                identity = AuthenticatedIdentity(
                    identity_type="foundry_bridge",
                    subject="azure-foundry-agent",
                    name="azure-foundry-agent",
                )
            else:
                return Response(
                    content=json.dumps({"error": exc.code, "message": str(exc)}),
                    status_code=401,
                    media_type="application/json",
                )
        body = await request.json()
        status_code, res = handler.handle_jsonrpc(body, identity=identity)
        if res is None:
            return Response(status_code=status_code)
        return Response(content=json.dumps(res, default=str), status_code=status_code, media_type="application/json")

    @mcp_app.get("/mcp")
    def mcp_info() -> dict[str, Any]:
        return {
            "server": server_name,
            "transport": "streamable-http",
            "auth_mode": cfg.mode,
            "sources": list(handler.toolkits.keys()),
            "tools": list(handler.tools.keys()),
        }

    @mcp_app.post("/tools/{tool_name}")
    async def rest_tool_endpoint(tool_name: str, request: Request) -> Response:
        """OpenAPI-compatible REST bridge to AgentFrontier MCP tools (used by GCP Playbooks)."""
        try:
            identity = authenticator.authenticate(request.headers)
        except AgentFrontierError as exc:
            if (
                os.environ.get("MCP_ALLOW_OPENAPI_PLAYBOOK", "true").lower() == "true"
                and not request.headers.get("x-api-key")
            ):
                from .auth import AuthenticatedIdentity

                identity = AuthenticatedIdentity(
                    identity_type="openapi_bridge",
                    subject="gcp-dialogflow-playbook",
                    name="gcp-dialogflow-playbook",
                )
            else:
                return Response(
                    content=json.dumps({"error": exc.code, "message": str(exc)}),
                    status_code=401,
                    media_type="application/json",
                )
        body = await request.json() if await request.body() else {}
        rpc = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": body},
        }
        status_code, res = handler.handle_jsonrpc(rpc, identity=identity)
        payload: Any = res or {}
        if isinstance(payload, dict) and "result" in payload and isinstance(payload["result"], dict):
            content_list = payload["result"].get("content") or []
            if content_list and isinstance(content_list[0], dict) and "text" in content_list[0]:
                try:
                    payload = json.loads(content_list[0]["text"])
                except Exception:
                    payload = {"text": content_list[0]["text"]}
        return Response(content=json.dumps(payload, default=str), status_code=status_code, media_type="application/json")

    return mcp_app
