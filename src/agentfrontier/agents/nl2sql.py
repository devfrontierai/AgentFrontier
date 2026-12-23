"""Knowledge-Graph-driven Text-to-SQL generation with GovernedSessionSQL rewriting.

Builds a metadata Knowledge Graph using :class:`~agentfrontier.graph.MemoryGraphStore` and
:class:`~agentfrontier.graph.GraphBuilder`, retrieves relevant schema context for a natural-language
question, generates a read-only SQL query using the LLM configured on :class:`AgentFrontier`, and
rewrites the SQL through :class:`~agentfrontier.governance.GovernedSessionSQL`.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from ..cache import CacheScope, MemoryCacheStore, SemanticCache, normalise_intent
from ..governance.enforce import GovernedSessionSQL
from ..graph import ALLOW_ALL, GraphBuilder, MemoryGraphStore
from ..model import ConnectionConfig, Scope
from ..protocols.sqlguard import require_read_only
from .llm import LLMConfig, LLMGateway, LLMMessage
from .semantic_match import HybridSemanticMatcher


_FILLER_WORDS = {
    "the", "a", "an", "all", "please", "me", "my", "show", "list", "get", "find", "retrieve",
    "fetch", "give", "can", "you", "and", "with", "their", "for", "of", "in", "to", "from", "any",
    "are", "is", "what", "which", "that", "this", "there", "have", "has",
    "records", "record", "data", "details", "information", "info", "table", "tables", "database", "db",
    "fields", "columns", "rows", "entries", "summary", "summarize", "check",
}


def _semantic_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9_-]+", normalise_intent(text))
    return {w for w in words if len(w) > 1 and w not in _FILLER_WORDS}


def _entity_literals(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+-\d+|\b\d+(?:\.\d+)?\b", text.lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    j = len(a & b) / len(a | b)
    overlap = len(a & b) / min(len(a), len(b))
    return max(j, 0.85 * overlap)


def _strip_sql_fences(text: str) -> str:
    s = (text or "").strip()
    m = re.search(r"```(?:sql)?\s*(.*?)```", s, re.IGNORECASE | re.DOTALL)
    if m:
        s = m.group(1).strip()
    return s.rstrip(";").strip()


class MetadataKnowledgeGraph:
    """Builds and queries a metadata Knowledge Graph for one :class:`ConnectionConfig`."""

    def __init__(self, af: Any, connection: ConnectionConfig, graph_store: Any = None):
        self.af = af
        self.connection = connection
        self.store = graph_store or getattr(af, "graph_store", None) or MemoryGraphStore()
        self.schema_catalog: dict[str, dict[str, Any]] = {}
        self.records: list[Any] = []
        self.lineage_records: list[Any] = []
        self.tag_records: list[Any] = []
        self.policy_records: list[Any] = []
        self.classification_results: list[dict[str, Any]] = []
        self._built = False

    def build(self, force: bool = False) -> None:
        if self._built and not force:
            return
        from ..governance.classify import RuleClassifier

        self.schema_catalog = {}
        self.records = []
        self.lineage_records = []
        self.tag_records = []
        self.policy_records = []
        self.classification_results = []
        builder = GraphBuilder(self.store, ["asset"], levels=self._levels())
        with self.af.open(self.connection) as s:
            for scope in self._leaf_scopes(s, Scope.root()):
                cursor = None
                while True:
                    page = s.datasets(scope, cursor, 500)
                    builder.add(page.records)
                    self.records.extend(page.records)
                    ds_names = [d.string("name") for d in page.records if d.string("name")]
                    if ds_names:
                        fields = s.records("field", scope, ds_names)
                        builder.add(fields)
                        self.records.extend(fields)
                        constraints = s.records("constraint", scope, ds_names) if s.supports("constraint") else []
                        builder.add(constraints)
                        self.records.extend(constraints)
                        for dname in ds_names:
                            cols = [
                                {
                                    "name": f.string("name"),
                                    "type": f.string("dataType"),
                                    "nullable": f.bool("nullable"),
                                }
                                for f in sorted(
                                    [x for x in fields if x.string("dataset") == dname],
                                    key=lambda x: x.int_value("ordinal") or 0,
                                )
                            ]
                            fks = [
                                {
                                    "type": c.string("type"),
                                    "columns": c.strings("columns"),
                                    "refDataset": c.string("refDataset"),
                                    "refColumns": c.strings("refColumns"),
                                }
                                for c in constraints
                                if c.string("dataset") == dname
                            ]
                            self.schema_catalog[dname] = {"columns": cols, "constraints": fks}
                    cursor = page.next_cursor
                    if cursor is None:
                        break
                if s.supports("lineage"):
                    try:
                        lin = s.records("lineage", scope)
                        builder.add(lin)
                        self.lineage_records.extend(lin)
                        self.records.extend(lin)
                    except Exception:
                        pass
                if s.supports("tag"):
                    try:
                        tags = s.records("tag", scope)
                        builder.add(tags)
                        self.tag_records.extend(tags)
                        self.records.extend(tags)
                    except Exception:
                        pass
                if s.supports("policy"):
                    try:
                        pols = s.records("policy", scope)
                        builder.add(pols)
                        self.policy_records.extend(pols)
                        self.records.extend(pols)
                    except Exception:
                        pass

        # Pre-compute classifications over KG schema catalog (no live DB calls)
        classifier = RuleClassifier.builtin()
        for dname, info in self.schema_catalog.items():
            for col in info["columns"]:
                cname = col.get("name") or ""
                hits = classifier.classify(cname, None, [])
                if hits:
                    self.classification_results.append({
                        "dataset": dname,
                        "field": cname,
                        "labels": [h.label for h in hits],
                        "rules": [h.rule for h in hits],
                    })
        self._built = True

    def get_lineage(self, dataset: str = "") -> dict[str, Any]:
        """Return lineage edges/records strictly from the built Knowledge Graph."""
        self.build()
        edges: list[dict[str, Any]] = []
        for rec in self.lineage_records:
            v = getattr(rec, "values", {}) or {}
            src_ds = str(v.get("sourceDataset") or v.get("upstream") or "")
            tgt_ds = str(v.get("targetDataset") or v.get("downstream") or v.get("dataset") or "")
            if dataset and dataset.lower() not in src_ds.lower() and dataset.lower() not in tgt_ds.lower():
                continue
            edges.append({"source": src_ds, "target": tgt_ds, "type": str(v.get("lineageType") or "dataflow"), "origin": "source_lineage"})
        # Derive structural FK lineage from KG constraints when explicit lineage is absent
        for dname, info in self.schema_catalog.items():
            for fk in info.get("constraints") or []:
                ref_ds = str(fk.get("refDataset") or "")
                if not ref_ds:
                    continue
                if dataset and dataset.lower() not in dname.lower() and dataset.lower() not in ref_ds.lower():
                    continue
                edges.append({
                    "source": ref_ds,
                    "target": dname,
                    "type": "foreign_key",
                    "columns": fk.get("columns") or [],
                    "ref_columns": fk.get("refColumns") or [],
                    "origin": "kg_constraint",
                })
        return {"source": self.connection.id, "dataset": dataset or "*", "edges": edges, "from_knowledge_graph": True}

    def get_lineage_graph(self, dataset: str = "") -> dict[str, Any]:
        """Return a node/edge lineage graph + Mermaid diagram from the Knowledge Graph."""
        lin = self.get_lineage(dataset=dataset)
        nodes_set: set[str] = set()
        for e in lin["edges"]:
            if e.get("source"):
                nodes_set.add(e["source"])
            if e.get("target"):
                nodes_set.add(e["target"])
        if not nodes_set:
            for dname in self.schema_catalog:
                if not dataset or dataset.lower() in dname.lower():
                    nodes_set.add(dname)
        nodes = [{"id": n, "type": "dataset"} for n in sorted(nodes_set)]
        mermaid_lines = ["flowchart LR"] + [f"  {e['source']} -->|{e['type']}| {e['target']}" for e in lin["edges"] if e.get("source") and e.get("target")]
        return {
            "source": self.connection.id,
            "nodes": nodes,
            "edges": lin["edges"],
            "mermaid": "\n".join(mermaid_lines),
            "from_knowledge_graph": True,
        }

    def get_classifications(self, dataset: str = "") -> dict[str, Any]:
        """Return field classifications computed from Knowledge Graph metadata."""
        self.build()
        items = [
            c for c in self.classification_results
            if not dataset or dataset.lower() in str(c.get("dataset", "")).lower()
        ]
        return {"source": self.connection.id, "dataset": dataset or "*", "classifications": items, "from_knowledge_graph": True}

    def get_labels(self, dataset: str = "") -> dict[str, Any]:
        """Return source tags and inferred sensitivity labels from the Knowledge Graph."""
        self.build()
        labels: list[dict[str, Any]] = []
        for rec in self.tag_records:
            v = getattr(rec, "values", {}) or {}
            ds = str(v.get("dataset") or v.get("target") or "")
            if dataset and dataset.lower() not in ds.lower():
                continue
            labels.append({"dataset": ds, "field": str(v.get("field") or ""), "label": str(v.get("name") or v.get("value") or ""), "origin": "source_tag"})
        for cls in self.classification_results:
            if dataset and dataset.lower() not in str(cls.get("dataset", "")).lower():
                continue
            for lbl in cls.get("labels") or []:
                labels.append({"dataset": cls["dataset"], "field": cls["field"], "label": lbl, "origin": "kg_classifier"})
        return {"source": self.connection.id, "dataset": dataset or "*", "labels": labels, "from_knowledge_graph": True}

    def get_policies(self) -> dict[str, Any]:
        """Return policy records indexed in the Knowledge Graph."""
        self.build()
        pols = [getattr(r, "values", {}) for r in self.policy_records]
        return {"source": self.connection.id, "policies": pols, "from_knowledge_graph": True}

    def transform(self, target_format: str, dataset: str = "") -> dict[str, Any]:
        """Transform Knowledge Graph records into OpenLineage, DataHub, OpenMetadata, OPA, FOCUS, OCSF, or OTel."""
        from ..translators import TranslationContext, translate

        self.build()
        recs = self.records
        if dataset:
            filtered = []
            for r in recs:
                v = getattr(r, "values", {}) or {}
                name_match = str(v.get("name") or v.get("dataset") or "")
                if dataset.lower() in name_match.lower():
                    filtered.append(r)
            recs = filtered
        ctx = TranslationContext(source=self.connection.id, definition=self.connection.type)
        docs = translate(target_format, recs, ctx)
        return {
            "source": self.connection.id,
            "format": target_format,
            "count": len(docs),
            "documents": docs,
            "from_knowledge_graph": True,
        }

    def list_datasets(self, filter: str = "") -> list[dict[str, Any]]:
        self.build()
        out: list[dict[str, Any]] = []
        for name, info in self.schema_catalog.items():
            if filter.lower() in name.lower():
                out.append({"name": name, "columns": len(info["columns"])})
        return out

    def describe_dataset(self, name: str) -> dict[str, Any] | None:
        self.build()
        short = name.split(".")[-1]
        info = self.schema_catalog.get(name) or self.schema_catalog.get(short)
        if info is None:
            return None
        return {"name": name, "columns": info["columns"], "keys": info["constraints"]}

    def retrieve_context(self, question: str) -> dict[str, Any]:
        self.build()
        terms = {t for t in re.findall(r"[a-zA-Z0-9_]+", question.lower()) if len(t) > 2}
        scored: list[tuple[int, str, dict[str, Any]]] = []
        for tname, info in self.schema_catalog.items():
            col_names = " ".join(c["name"].lower() for c in info["columns"])
            hay = f"{tname.lower()} {col_names}"
            score = sum(1 for t in terms if t in hay)
            scored.append((score, tname, info))
        scored.sort(key=lambda x: x[0], reverse=True)
        # Include top matching tables, or all tables if small schema
        selected = scored if len(scored) <= 8 else scored[:6]
        tables = {name: info for _, name, info in selected}
        graph_stats = {
            "total_nodes": len(self.store.nodes(where=None)) if hasattr(self.store, "nodes") else len(self.schema_catalog),
            "tables_indexed": list(self.schema_catalog.keys()),
        }
        return {"tables": tables, "graph": graph_stats}

    def _levels(self) -> list[str]:
        defn = self.af.definition(self.connection.type)
        if not defn:
            return []
        return [lv.name if hasattr(lv, "name") else str(lv) for lv in defn.hierarchy]

    def _leaf_scopes(self, s: Any, scope: Scope):
        if scope.depth >= len(s.hierarchy):
            yield scope
            return
        for c in s.containers(scope):
            yield from self._leaf_scopes(s, scope.with_(c.string("level"), c.string("name")))


class KnowledgeGraphSQLGenerator:
    """Translates English questions into policy-rewritten SQL via Metadata KG + LLM + GovernedSessionSQL."""

    def __init__(
        self,
        af: Any,
        connection: ConnectionConfig,
        llm_gateway: LLMGateway | None = None,
        governance: Any = None,
        semantic_cache: SemanticCache | None = None,
    ):
        self.af = af
        self.connection = connection
        self.source_name = connection.id or connection.type
        self.dialect = "sqlite" if connection.type == "sqlite" else "postgresql"
        self.kg = af.knowledge_graph(connection) if hasattr(af, "knowledge_graph") else MetadataKnowledgeGraph(af, connection)
        self.llm_gateway = llm_gateway or af.llm_gateway()
        self.governance = governance if governance is not None else getattr(af, "governance", None)
        self.semantic_cache = semantic_cache or getattr(af, "semantic_cache", None) or SemanticCache(MemoryCacheStore())
        syn_groups = getattr(af, "synonym_groups", ())
        self.matcher = HybridSemanticMatcher(threshold=0.52, synonym_groups=syn_groups)
        self._semantic_index: list[tuple[str, str, dict[str, Any]]] = []
        self._hydrated = False

    def _hydrate_from_store(self) -> None:
        if self._hydrated:
            return
        self._hydrated = True
        store = self.semantic_cache.store
        mem_mgr = getattr(store, "memory", None)
        if mem_mgr is None:
            return
        try:
            recs = mem_mgr.store.search_memory(query="", namespace="semantic_cache", limit=100)
            for r in recs:
                entry = store._deserialize(r.content) if hasattr(store, "_deserialize") else None
                if entry is None or entry.kind != "artifact" or not isinstance(entry.value, dict):
                    continue
                val = entry.value
                q = val.get("question")
                if not q or entry.scope.source != self.source_name:
                    continue
                s_key = f"{entry.scope.source}|{entry.scope.model_version}|{entry.scope.policy_version}"
                self._semantic_index.append((s_key, q, val))
                self.matcher.index_document(q)
        except Exception:  # noqa: BLE001
            pass

    def generate_sql(self, question: str, *, limit: int = 100) -> dict[str, Any]:
        t0 = time.perf_counter()
        self._hydrate_from_store()
        kg_ctx = self.kg.retrieve_context(question)
        tables = kg_ctx["tables"]
        llm_cfg: LLMConfig = self.llm_gateway.config
        cache_store_name = type(self.semantic_cache.store).__name__
        kg_diag = {
            "kg_used": True,
            "graph_store": type(self.kg.store).__name__,
            "kg_nodes_total": kg_ctx["graph"]["total_nodes"],
            "tables_selected": list(tables.keys()),
            "columns_by_table": {t: [c["name"] for c in info["columns"]] for t, info in tables.items()},
            "db_metadata_calls_saved": True,
        }

        c_scope = CacheScope(
            purpose="nl2sql",
            source=self.source_name,
            model_version=f"{llm_cfg.provider}:{llm_cfg.resolved_model()}",
            policy_version=getattr(getattr(self.governance, "pdp", None), "version", None) if self.governance else None,
        )
        norm_req = {"question": normalise_intent(question), "limit": limit, "tables": sorted(tables.keys())}
        hit = self.semantic_cache.get("artifact", c_scope, norm_req)
        if hit is not None and isinstance(hit.value, dict):
            cached = dict(hit.value)
            prev_tok = int(((cached.get("diagnostics") or {}).get("token_usage") or {}).get("total_tokens", 0) or 0)
            cached["diagnostics"] = {
                **dict(cached.get("diagnostics") or {}),
                "execution_path": "semantic_cache_hit",
                "llm_used": False,
                "cache_hit": True,
                "cache_key": hit.key,
                "knowledge_graph": kg_diag,
                "semantic_cache": {
                    "cache_store": cache_store_name,
                    "cache_hit": True,
                    "match_type": "exact",
                    "similarity_score": 1.0,
                    "tokens_saved": prev_tok,
                },
                "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            }
            return cached

        # Hybrid Semantic Vector Search within same scope (TF-IDF unigram/bigram + char 3/4-gram + canonical concepts)
        scope_key = f"{c_scope.source}|{c_scope.model_version}|{c_scope.policy_version}"
        candidates = [(q_text, val) for s_key, q_text, val in reversed(self._semantic_index) if s_key == scope_key]
        best_score, match_method, best_entry = self.matcher.find_best(question, candidates)
        if best_entry is not None:
            cached = dict(best_entry)
            prev_tok = int(((cached.get("diagnostics") or {}).get("token_usage") or {}).get("total_tokens", 0) or 0)
            cached["question"] = question
            cached["diagnostics"] = {
                **dict(cached.get("diagnostics") or {}),
                "execution_path": "semantic_cache_hit",
                "llm_used": False,
                "cache_hit": True,
                "knowledge_graph": kg_diag,
                "semantic_cache": {
                    "cache_store": cache_store_name,
                    "cache_hit": True,
                    "match_type": match_method,
                    "similarity_score": best_score,
                    "tokens_saved": prev_tok,
                },
                "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            }
            return cached

        # Generate SQL using AgentFrontier's initialized LLMGateway (or deterministic Mock fallback)
        if (llm_cfg.provider or "mock").lower() == "mock":
            raw_sql = self._deterministic_mock_sql(question, tables, limit=limit)
            llm_diag: dict[str, Any] = {
                "execution_path": "deterministic_api",
                "llm_used": False,
                "provider": "mock",
                "model": llm_cfg.resolved_model(),
                "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
        else:
            schema_desc = json.dumps(tables, indent=2)
            sys_prompt = (
                f"You are an expert {self.dialect} SQL generator inside AgentFrontier.\n"
                "Given ONLY the Metadata Knowledge Graph schema below, write ONE read-only SELECT statement "
                "that answers the user's question.\n"
                "Rules:\n"
                "- Use ONLY exact table names and column names from the schema.\n"
                "- Do NOT use SELECT *; list explicit column names so policy rewriting can mask sensitive columns.\n"
                "- Output ONLY the raw SQL query with no markdown fences or explanation.\n\n"
                f"KNOWLEDGE GRAPH SCHEMA ({self.source_name}):\n{schema_desc}"
            )
            resp = self.llm_gateway.complete(
                [
                    LLMMessage(role="system", content=sys_prompt),
                    LLMMessage(role="user", content=f"Question: {question}\nMax rows: {limit}"),
                ],
                use_cache=False,
            )
            raw_sql = _strip_sql_fences(resp.content)
            llm_diag = dict(resp.diagnostics)

        clean_sql = require_read_only(raw_sql)

        # Rewrite SQL using GovernedSessionSQL
        if self.governance is not None:
            rewriter = GovernedSessionSQL(self.governance, source=self.source_name, dialect=self.dialect)
            gov_res = rewriter.rewrite(clean_sql)
            governed_sql = gov_res.governed_sql
            gov_info = {
                "policy_applied": gov_res.policy_applied,
                "rewritten": gov_res.rewritten,
                "masked_fields": gov_res.masked_fields,
                "dropped_fields": gov_res.dropped_fields,
                "row_filters": gov_res.row_filters,
                "remaining_obligations": gov_res.remaining_obligations,
            }
        else:
            governed_sql = clean_sql
            gov_info = {
                "policy_applied": False,
                "rewritten": False,
                "masked_fields": [],
                "dropped_fields": [],
                "row_filters": [],
                "remaining_obligations": [],
            }

        out = {
            "source": self.source_name,
            "dialect": self.dialect,
            "question": question,
            "raw_sql": clean_sql,
            "governed_sql": governed_sql,
            "kg_tables": list(tables.keys()),
            "governance": gov_info,
            "diagnostics": {
                **llm_diag,
                "cache_hit": False,
                "governance_applied": gov_info["policy_applied"],
                "sql_rewritten": gov_info["rewritten"],
                "knowledge_graph": kg_diag,
                "policy": {
                    "policy_applied": gov_info["policy_applied"],
                    "policy_version": c_scope.policy_version,
                    "sql_rewritten": gov_info["rewritten"],
                    "masked_fields": gov_info["masked_fields"],
                    "dropped_fields": gov_info["dropped_fields"],
                    "row_filters": gov_info["row_filters"],
                },
                "semantic_cache": {
                    "cache_store": cache_store_name,
                    "cache_hit": False,
                    "match_type": "miss",
                    "similarity_score": 0.0,
                    "tokens_saved": 0,
                },
                "elapsed_ms": int((time.perf_counter() - t0) * 1000),
            },
        }
        ttl_s = max(float(getattr(self.semantic_cache, "default_ttl_s", 3600) or 3600), 3600.0)
        self.semantic_cache.put("artifact", c_scope, norm_req, out, ttl_s=ttl_s)
        self.matcher.index_document(question)
        self._semantic_index.append((scope_key, question, out))
        return out

    def _deterministic_mock_sql(self, question: str, tables: dict[str, Any], limit: int) -> str:
        q = question.lower()
        chosen = next(iter(tables.keys()))
        best_score = -1
        for tname, info in tables.items():
            cols = " ".join(c["name"].lower() for c in info["columns"])
            score = sum(1 for w in re.findall(r"[a-z0-9_]+", q) if len(w) > 2 and w in f"{tname.lower()} {cols}")
            if score > best_score:
                best_score = score
                chosen = tname
        col_list = ", ".join(c["name"] for c in tables[chosen]["columns"])
        return f"SELECT {col_list} FROM {chosen} LIMIT {limit}"
