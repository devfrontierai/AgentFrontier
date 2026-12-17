"""AgentFrontier tool abstractions and data-source toolkit for AI agents."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..cache import CacheScope, SemanticCache, normalise_intent
from ..errors import AgentFrontierError
from ..model import ConnectionConfig, QueryRequest, Scope

MAX_ROWS = 200
MAX_CELL_CHARS = 500


def _cell(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float)):
        return v
    s = str(v)
    return s if len(s) <= MAX_CELL_CHARS else s[: MAX_CELL_CHARS - 3] + "..."


@dataclass
class AgentTool:
    """Framework-agnostic tool definition."""

    name: str
    description: str
    fn: Callable[..., Any]
    parameters: dict[str, Any] = field(default_factory=dict)

    def invoke(self, **kwargs: Any) -> Any:
        return self.fn(**kwargs)


class DataSourceToolkit:
    """Wraps one :class:`ConnectionConfig` via :class:`AgentFrontier` into safe, read-only agent tools."""

    def __init__(
        self,
        af: Any,
        connection: ConnectionConfig,
        allow_queries: bool = True,
        governance: Any = None,
        semantic_cache: SemanticCache | None = None,
        llm_gateway: Any = None,
    ):
        self.af = af
        self.connection = connection
        self.allow_queries = allow_queries
        self.governance = governance
        self.semantic_cache = semantic_cache or getattr(af, "semantic_cache", None)
        self.llm_gateway = llm_gateway
        self._sql_generator: Any = None
        defn = af.definition(connection.type)
        self.levels: list[str] = [lv.name if hasattr(lv, "name") else str(lv) for lv in defn.hierarchy] if defn else []

    def _active_governance(self) -> Any:
        return self.governance if self.governance is not None else getattr(self.af, "governance", None)

    def _cache_scope(self, purpose: str) -> CacheScope:
        gov = self._active_governance()
        principal = getattr(gov, "subject", "anonymous") if gov is not None else "anonymous"
        return CacheScope(purpose=purpose, source=self.source_name, principal=principal)

    @property
    def source_name(self) -> str:
        return self.connection.id or self.connection.type

    def list_datasets(self, filter: str = "") -> dict[str, Any]:
        if hasattr(self.af, "knowledge_graph"):
            kg = self.af.knowledge_graph(self.connection)
            return {
                "source": self.source_name,
                "datasets": kg.list_datasets(filter=filter),
                "diagnostics": {"execution_path": "knowledge_graph", "llm_used": False, "cache_hit": False},
            }
        out: list[dict[str, Any]] = []
        with self.af.open(self.connection) as s:
            for scope in self._leaf_scopes(s, Scope.root()):
                cursor = None
                while True:
                    page = s.datasets(scope, cursor, 500)
                    for d in page.records:
                        name = self._qualified(scope, d, "name")
                        if filter.lower() in name.lower():
                            item = {
                                k: v
                                for k, v in {
                                    "name": name,
                                    "type": d.string("type"),
                                    "description": d.string("comment"),
                                    "rows": d.long_value("rowCount"),
                                }.items()
                                if v is not None
                            }
                            out.append(item)
                    cursor = page.next_cursor
                    if cursor is None or len(out) >= 1000:
                        break
        return {"source": self.source_name, "datasets": out[:1000]}

    def describe_dataset(self, name: str) -> dict[str, Any]:
        if hasattr(self.af, "knowledge_graph"):
            kg = self.af.knowledge_graph(self.connection)
            desc = kg.describe_dataset(name)
            if desc is None:
                return {"error": "NOT_FOUND", "message": f"no dataset {name!r}"}
            return {
                "source": self.source_name,
                **desc,
                "diagnostics": {"execution_path": "knowledge_graph", "llm_used": False, "cache_hit": False},
            }
        scope, dataset = self._split(name)
        with self.af.open(self.connection) as s:
            fields = s.records("field", scope, [dataset])
            if not fields:
                return {"error": "NOT_FOUND", "message": f"no dataset {name!r}"}
            keys = s.records("constraint", scope, [dataset]) if s.supports("constraint") else []
        return {
            "source": self.source_name,
            "name": name,
            "columns": [
                {
                    k: v
                    for k, v in {
                        "name": f.string("name"),
                        "type": f.string("dataType"),
                        "nullable": f.bool("nullable"),
                    }.items()
                    if v is not None
                }
                for f in sorted(fields, key=lambda f: f.int_value("ordinal") or 0)
            ],
            "keys": [
                {"type": c.string("type"), "columns": c.strings("columns")}
                for c in keys
            ],
        }

    def sample_rows(self, name: str, limit: int = 10) -> dict[str, Any]:
        scope, dataset = self._split(name)
        gov = self._active_governance()
        with self.af.open(self.connection, governance=gov) as s:
            rows = s.sample(scope, dataset, max(1, min(limit, MAX_ROWS)))
        return {
            "source": self.source_name,
            "name": name,
            "rows": [{k: _cell(v) for k, v in r.values.items()} for r in rows],
            "diagnostics": {
                "execution_path": "deterministic_api",
                "llm_used": False,
                "cache_hit": False,
                "governance_applied": gov is not None,
            },
        }

    def run_query(self, sql: str, max_rows: int = 50, scope: str = "") -> dict[str, Any]:
        if not self.allow_queries:
            return {"error": "DISABLED", "message": "ad hoc queries are disabled"}
        t0 = time.perf_counter()
        gov = self._active_governance()
        try:
            masked_before = getattr(gov, "masked", 0) if gov is not None else 0
            req = QueryRequest(
                sql,
                scope=self._scope(scope.split(".") if scope else []),
                max_rows=max(1, min(max_rows, MAX_ROWS)),
                timeout_seconds=30,
            )
            with self.af.open(self.connection, governance=gov) as s:
                res = s.query(req)
            masked_delta = (getattr(gov, "masked", 0) - masked_before) if gov is not None else 0
            names = [c.name for c in res.columns]
            return {
                "source": self.source_name,
                "columns": [{"name": c.name, "type": c.type_name} for c in res.columns],
                "rows": [dict(zip(names, map(_cell, row))) for row in res.rows],
                "truncated": res.truncated,
                "elapsedMs": res.elapsed_ms,
                "diagnostics": {
                    "execution_path": "deterministic_api",
                    "llm_used": False,
                    "cache_hit": False,
                    "governance_applied": gov is not None,
                    "masked_rows": masked_delta,
                    "elapsed_ms": int((time.perf_counter() - t0) * 1000),
                },
            }
        except AgentFrontierError as e:
            return {
                "source": self.source_name,
                "error": e.code,
                "message": str(e),
                "diagnostics": {
                    "execution_path": "deterministic_api",
                    "llm_used": False,
                    "cache_hit": False,
                    "governance_applied": gov is not None,
                    "elapsed_ms": int((time.perf_counter() - t0) * 1000),
                },
            }

    def generate_sql(self, question: str, limit: int = 100) -> dict[str, Any]:
        """Generate a policy-rewritten SQL query from English using Metadata Knowledge Graph + LLM + GovernedSessionSQL."""
        from .nl2sql import KnowledgeGraphSQLGenerator

        if self._sql_generator is None:
            self._sql_generator = KnowledgeGraphSQLGenerator(
                af=self.af,
                connection=self.connection,
                llm_gateway=self.llm_gateway,
                governance=self._active_governance(),
                semantic_cache=self.semantic_cache,
            )
        return self._sql_generator.generate_sql(question, limit=max(1, min(limit, MAX_ROWS)))

    def as_tools(self) -> list[AgentTool]:
        prefix = self.source_name.replace("-", "_")
        return [
            AgentTool(
                name=f"{prefix}_generate_sql",
                description=(
                    f"Generate a governed, policy-rewritten read-only SQL query from an English question "
                    f"for {self.source_name} using AgentFrontier's Metadata Knowledge Graph and GovernedSessionSQL. "
                    f"Always call this before {prefix}_run_query when table/column names are not known."
                ),
                fn=self.generate_sql,
                parameters={"question": {"type": "string"}, "limit": {"type": "integer"}},
            ),
            AgentTool(
                name=f"{prefix}_list_datasets",
                description=f"List tables/datasets in {self.source_name}.",
                fn=self.list_datasets,
                parameters={"filter": {"type": "string"}},
            ),
            AgentTool(
                name=f"{prefix}_describe_dataset",
                description=f"Describe columns and keys of a dataset in {self.source_name}.",
                fn=self.describe_dataset,
                parameters={"name": {"type": "string"}},
            ),
            AgentTool(
                name=f"{prefix}_sample_rows",
                description=f"Fetch sample rows from a dataset in {self.source_name}.",
                fn=self.sample_rows,
                parameters={"name": {"type": "string"}, "limit": {"type": "integer"}},
            ),
            AgentTool(
                name=f"{prefix}_run_query",
                description=f"Execute a read-only SQL query against {self.source_name}.",
                fn=self.run_query,
                parameters={"sql": {"type": "string"}, "max_rows": {"type": "integer"}},
            ),
        ]

    # --- helpers ---

    def _leaf_scopes(self, s: Any, scope: Scope):
        if scope.depth >= len(s.hierarchy):
            yield scope
            return
        for c in s.containers(scope):
            yield from self._leaf_scopes(s, scope.with_(c.string("level"), c.string("name")))

    def _qualified(self, scope: Scope, record: Any, name_key: str) -> str:
        parts = [scope.get(lv) for lv in self.levels]
        parts.append(record.string(name_key))
        return ".".join(p for p in parts if p)

    def _split(self, name: str) -> tuple[Scope, str]:
        parts = [p for p in name.split(".") if p]
        if len(parts) <= 1:
            return Scope.root(), name
        return self._scope(parts[:-1]), parts[-1]

    def _scope(self, values: list[str]) -> Scope:
        s = Scope.root()
        for lv, v in zip(self.levels, values):
            if v:
                s = s.with_(lv, v)
        return s
