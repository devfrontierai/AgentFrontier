"""Foundry-aligned agentic memory: Thread memory, Episodic memory, Working memory, and Semantic recall.

Provides both an in-memory store and a persistent SQLite-backed store using Python's standard library,
modeled after Microsoft Foundry's Threads, Runs, Steps, and Persistent Memory concepts.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@dataclass
class ThreadMessage:
    id: str
    thread_id: str
    role: str  # "user" | "assistant" | "system" | "tool"
    content: str
    actor_id: str = "anonymous"
    actor_role: str = "user"
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class MemoryRecord:
    id: str
    namespace: str  # e.g. "episodic", "semantic", "working"
    key: str
    content: str
    actor_id: str | None = None
    importance: float = 0.5
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class FoundryRunRecord:
    run_id: str
    thread_id: str
    agent_name: str
    platform: str
    status: str  # "queued" | "in_progress" | "completed" | "failed"
    started_at: float
    completed_at: float | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class MemoryStore(Protocol):
    def create_thread(self, actor_id: str, actor_role: str, metadata: dict[str, Any] | None = None) -> str: ...
    def add_message(self, thread_id: str, role: str, content: str, actor_id: str = "anonymous",
                    actor_role: str = "user", metadata: dict[str, Any] | None = None) -> ThreadMessage: ...
    def get_messages(self, thread_id: str, limit: int = 50) -> list[ThreadMessage]: ...
    def list_threads(self, actor_id: str | None = None) -> list[dict[str, Any]]: ...
    def put_memory(self, namespace: str, key: str, content: str, actor_id: str | None = None,
                   importance: float = 0.5, metadata: dict[str, Any] | None = None) -> MemoryRecord: ...
    def search_memory(self, query: str, namespace: str | None = None, actor_id: str | None = None,
                      limit: int = 10) -> list[MemoryRecord]: ...
    def record_run(self, run: FoundryRunRecord) -> None: ...
    def list_runs(self, thread_id: str | None = None, limit: int = 25) -> list[FoundryRunRecord]: ...


class InMemoryStore:
    """Thread-safe in-memory Foundry memory store."""

    def __init__(self):
        self._lock = threading.Lock()
        self._threads: dict[str, dict[str, Any]] = {}
        self._messages: dict[str, list[ThreadMessage]] = {}
        self._memories: list[MemoryRecord] = []
        self._runs: list[FoundryRunRecord] = []

    def create_thread(self, actor_id: str, actor_role: str, metadata: dict[str, Any] | None = None) -> str:
        tid = f"thread_{uuid.uuid4().hex[:12]}"
        with self._lock:
            self._threads[tid] = {
                "thread_id": tid,
                "actor_id": actor_id,
                "actor_role": actor_role,
                "created_at": time.time(),
                "metadata": dict(metadata or {}),
            }
            self._messages[tid] = []
        return tid

    def add_message(self, thread_id: str, role: str, content: str, actor_id: str = "anonymous",
                    actor_role: str = "user", metadata: dict[str, Any] | None = None) -> ThreadMessage:
        with self._lock:
            if thread_id not in self._threads:
                self._threads[thread_id] = {
                    "thread_id": thread_id,
                    "actor_id": actor_id,
                    "actor_role": actor_role,
                    "created_at": time.time(),
                    "metadata": {},
                }
                self._messages[thread_id] = []
            msg = ThreadMessage(
                id=f"msg_{uuid.uuid4().hex[:12]}",
                thread_id=thread_id,
                role=role,
                content=content,
                actor_id=actor_id,
                actor_role=actor_role,
                metadata=dict(metadata or {}),
            )
            self._messages[thread_id].append(msg)
            return msg

    def get_messages(self, thread_id: str, limit: int = 50) -> list[ThreadMessage]:
        with self._lock:
            return list(self._messages.get(thread_id, []))[-limit:]

    def list_threads(self, actor_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            threads = list(self._threads.values())
            if actor_id is not None:
                threads = [t for t in threads if t["actor_id"] == actor_id]
            return sorted(threads, key=lambda t: t["created_at"], reverse=True)

    def put_memory(self, namespace: str, key: str, content: str, actor_id: str | None = None,
                   importance: float = 0.5, metadata: dict[str, Any] | None = None) -> MemoryRecord:
        rec = MemoryRecord(
            id=f"mem_{uuid.uuid4().hex[:12]}",
            namespace=namespace,
            key=key,
            content=content,
            actor_id=actor_id,
            importance=importance,
            metadata=dict(metadata or {}),
        )
        with self._lock:
            self._memories.append(rec)
        return rec

    def search_memory(self, query: str, namespace: str | None = None, actor_id: str | None = None,
                      limit: int = 10) -> list[MemoryRecord]:
        terms = [t for t in query.lower().split() if len(t) > 1]
        with self._lock:
            scored: list[tuple[float, MemoryRecord]] = []
            for m in self._memories:
                if namespace and m.namespace != namespace:
                    continue
                if actor_id and m.actor_id not in (None, actor_id):
                    continue
                hay = f"{m.key} {m.content}".lower()
                hits = sum(1 for t in terms if t in hay) if terms else 1
                if hits > 0 or not terms:
                    scored.append((hits + m.importance, m))
            scored.sort(key=lambda pair: (pair[0], pair[1].created_at), reverse=True)
            return [m for _, m in scored[:limit]]

    def record_run(self, run: FoundryRunRecord) -> None:
        with self._lock:
            self._runs = [r for r in self._runs if r.run_id != run.run_id]
            self._runs.append(run)

    def list_runs(self, thread_id: str | None = None, limit: int = 25) -> list[FoundryRunRecord]:
        with self._lock:
            runs = list(self._runs)
            if thread_id:
                runs = [r for r in runs if r.thread_id == thread_id]
            return sorted(runs, key=lambda r: r.started_at, reverse=True)[:limit]


class SQLiteMemoryStore:
    """Persistent SQLite-backed Foundry memory store (Threads, Messages, Episodic/Semantic Memory, Runs)."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS foundry_threads (
                    thread_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS foundry_messages (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS foundry_memories (
                    id TEXT PRIMARY KEY,
                    namespace TEXT NOT NULL,
                    mem_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    actor_id TEXT,
                    importance REAL NOT NULL,
                    created_at REAL NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS foundry_runs (
                    run_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    completed_at REAL,
                    steps_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                """
            )

    def create_thread(self, actor_id: str, actor_role: str, metadata: dict[str, Any] | None = None) -> str:
        tid = f"thread_{uuid.uuid4().hex[:12]}"
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO foundry_threads (thread_id, actor_id, actor_role, created_at, metadata_json) VALUES (?, ?, ?, ?, ?)",
                (tid, actor_id, actor_role, time.time(), json.dumps(metadata or {})),
            )
        return tid

    def add_message(self, thread_id: str, role: str, content: str, actor_id: str = "anonymous",
                    actor_role: str = "user", metadata: dict[str, Any] | None = None) -> ThreadMessage:
        msg = ThreadMessage(
            id=f"msg_{uuid.uuid4().hex[:12]}",
            thread_id=thread_id,
            role=role,
            content=content,
            actor_id=actor_id,
            actor_role=actor_role,
            metadata=dict(metadata or {}),
        )
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO foundry_threads (thread_id, actor_id, actor_role, created_at, metadata_json) VALUES (?, ?, ?, ?, ?)",
                (thread_id, actor_id, actor_role, time.time(), "{}"),
            )
            conn.execute(
                "INSERT INTO foundry_messages (id, thread_id, role, content, actor_id, actor_role, created_at, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (msg.id, msg.thread_id, msg.role, msg.content, msg.actor_id, msg.actor_role, msg.created_at,
                 json.dumps(msg.metadata)),
            )
        return msg

    def get_messages(self, thread_id: str, limit: int = 50) -> list[ThreadMessage]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM foundry_messages WHERE thread_id = ? ORDER BY created_at DESC LIMIT ?",
                (thread_id, limit),
            ).fetchall()
        rows = list(reversed(rows))
        return [
            ThreadMessage(
                id=r["id"],
                thread_id=r["thread_id"],
                role=r["role"],
                content=r["content"],
                actor_id=r["actor_id"],
                actor_role=r["actor_role"],
                created_at=r["created_at"],
                metadata=json.loads(r["metadata_json"]),
            )
            for r in rows
        ]

    def list_threads(self, actor_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock, self._conn() as conn:
            if actor_id is not None:
                rows = conn.execute(
                    "SELECT * FROM foundry_threads WHERE actor_id = ? ORDER BY created_at DESC", (actor_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM foundry_threads ORDER BY created_at DESC").fetchall()
        return [
            {
                "thread_id": r["thread_id"],
                "actor_id": r["actor_id"],
                "actor_role": r["actor_role"],
                "created_at": r["created_at"],
                "metadata": json.loads(r["metadata_json"]),
            }
            for r in rows
        ]

    def put_memory(self, namespace: str, key: str, content: str, actor_id: str | None = None,
                   importance: float = 0.5, metadata: dict[str, Any] | None = None) -> MemoryRecord:
        rec = MemoryRecord(
            id=f"mem_{uuid.uuid4().hex[:12]}",
            namespace=namespace,
            key=key,
            content=content,
            actor_id=actor_id,
            importance=importance,
            metadata=dict(metadata or {}),
        )
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO foundry_memories (id, namespace, mem_key, content, actor_id, importance, created_at, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (rec.id, rec.namespace, rec.key, rec.content, rec.actor_id, rec.importance, rec.created_at,
                 json.dumps(rec.metadata)),
            )
        return rec

    def search_memory(self, query: str, namespace: str | None = None, actor_id: str | None = None,
                      limit: int = 10) -> list[MemoryRecord]:
        sql = "SELECT * FROM foundry_memories WHERE 1=1"
        params: list[Any] = []
        if namespace:
            sql += " AND namespace = ?"
            params.append(namespace)
        if actor_id:
            sql += " AND (actor_id IS NULL OR actor_id = ?)"
            params.append(actor_id)
        sql += " ORDER BY created_at DESC LIMIT 250"
        with self._lock, self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        terms = [t for t in query.lower().split() if len(t) > 1]
        scored: list[tuple[float, MemoryRecord]] = []
        for r in rows:
            rec = MemoryRecord(
                id=r["id"],
                namespace=r["namespace"],
                key=r["mem_key"],
                content=r["content"],
                actor_id=r["actor_id"],
                importance=r["importance"],
                created_at=r["created_at"],
                metadata=json.loads(r["metadata_json"]),
            )
            hay = f"{rec.key} {rec.content}".lower()
            hits = sum(1 for t in terms if t in hay) if terms else 1
            if hits > 0 or not terms:
                scored.append((hits + rec.importance, rec))
        scored.sort(key=lambda pair: (pair[0], pair[1].created_at), reverse=True)
        return [m for _, m in scored[:limit]]

    def record_run(self, run: FoundryRunRecord) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO foundry_runs "
                "(run_id, thread_id, agent_name, platform, status, started_at, completed_at, steps_json, metadata_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run.run_id,
                    run.thread_id,
                    run.agent_name,
                    run.platform,
                    run.status,
                    run.started_at,
                    run.completed_at,
                    json.dumps(run.steps, default=str),
                    json.dumps(run.metadata, default=str),
                ),
            )

    def list_runs(self, thread_id: str | None = None, limit: int = 25) -> list[FoundryRunRecord]:
        with self._lock, self._conn() as conn:
            if thread_id:
                rows = conn.execute(
                    "SELECT * FROM foundry_runs WHERE thread_id = ? ORDER BY started_at DESC LIMIT ?",
                    (thread_id, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM foundry_runs ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
        return [
            FoundryRunRecord(
                run_id=r["run_id"],
                thread_id=r["thread_id"],
                agent_name=r["agent_name"],
                platform=r["platform"],
                status=r["status"],
                started_at=r["started_at"],
                completed_at=r["completed_at"],
                steps=json.loads(r["steps_json"]),
                metadata=json.loads(r["metadata_json"]),
            )
            for r in rows
        ]


class FoundryMemoryManager:
    """High-level Microsoft Foundry memory facade over :class:`MemoryStore`."""

    def __init__(self, store: MemoryStore | None = None):
        self.store: MemoryStore = store or InMemoryStore()

    def ensure_thread(self, thread_id: str | None, actor_id: str, actor_role: str) -> str:
        if thread_id:
            return thread_id
        return self.store.create_thread(actor_id=actor_id, actor_role=actor_role)

    def remember_episode(self, key: str, summary: str, actor_id: str | None = None,
                         metadata: dict[str, Any] | None = None) -> MemoryRecord:
        return self.store.put_memory("episodic", key, summary, actor_id=actor_id, importance=0.8, metadata=metadata)

    def remember_fact(self, key: str, fact: str, actor_id: str | None = None,
                      metadata: dict[str, Any] | None = None) -> MemoryRecord:
        return self.store.put_memory("semantic", key, fact, actor_id=actor_id, importance=0.7, metadata=metadata)

    def recall(self, query: str, actor_id: str | None = None, limit: int = 8) -> list[MemoryRecord]:
        return self.store.search_memory(query=query, actor_id=actor_id, limit=limit)


class FoundryCacheStore:
    """Implements :class:`~agentfrontier.cache.CacheStore` backed by :class:`FoundryMemoryManager`.

    Used automatically when an agent is orchestrated or deployed for ``microsoft_foundry``.
    """

    NAMESPACE = "semantic_cache"

    def __init__(self, memory: FoundryMemoryManager):
        self.memory = memory
        self._lock = threading.Lock()
        self._index: dict[str, Any] = {}

    def get(self, key: str):
        with self._lock:
            if key in self._index:
                return self._index[key]
        # Fallback: check persisted Foundry memory records
        matches = self.memory.store.search_memory(query=key, namespace=self.NAMESPACE, limit=10)
        for m in matches:
            if m.key == key:
                entry = self._deserialize(m.content)
                if entry is not None:
                    with self._lock:
                        self._index[key] = entry
                    return entry
        return None

    def put(self, entry: Any) -> None:
        with self._lock:
            self._index[entry.key] = entry
        payload = self._serialize(entry)
        self.memory.store.put_memory(
            namespace=self.NAMESPACE,
            key=entry.key,
            content=payload,
            actor_id=entry.scope.principal,
            importance=0.6,
            metadata={"kind": entry.kind, "source": entry.scope.source},
        )

    def delete(self, key: str) -> None:
        with self._lock:
            self._index.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._index.clear()

    @staticmethod
    def _serialize(entry: Any) -> str:
        return json.dumps(
            {
                "key": entry.key,
                "kind": entry.kind,
                "value": entry.value,
                "scope": {
                    "tenant": entry.scope.tenant,
                    "principal": entry.scope.principal,
                    "purpose": entry.scope.purpose,
                    "source": entry.scope.source,
                    "schema_version": entry.scope.schema_version,
                    "policy_version": entry.scope.policy_version,
                    "model_version": entry.scope.model_version,
                    "embedding_version": entry.scope.embedding_version,
                },
                "depends_on": list(entry.depends_on),
                "created_at": entry.created_at,
                "ttl_s": entry.ttl_s,
                "hits": entry.hits,
            },
            default=str,
        )

    @staticmethod
    def _deserialize(raw: str):
        from ..cache import CacheEntry, CacheScope

        try:
            d = json.loads(raw)
            sc = d["scope"]
            return CacheEntry(
                key=d["key"],
                kind=d["kind"],
                value=d["value"],
                scope=CacheScope(**sc),
                depends_on=frozenset(d.get("depends_on") or ()),
                created_at=float(d["created_at"]),
                ttl_s=d.get("ttl_s"),
                hits=int(d.get("hits", 0)),
            )
        except Exception:  # noqa: BLE001
            return None
