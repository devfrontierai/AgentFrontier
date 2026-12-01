"""Cancelling a run and interrupting a running statement (mirrors CancellationTest.java)."""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from agentfrontier import (AgentFrontier, AgentFrontierError, Cancellation, ConnectionConfig, PipelineConfig,
                           QueryRequest, Scope)

# Counts to a billion: minutes in SQLite, so only an interrupt or a timeout ends it.
SLOW = "with recursive c(x) as (select 1 union all select x + 1 from c where x < 1000000000) select count(*) from c"


def _db(tmp_path, tables: int = 3) -> str:
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as c:
        for i in range(tables):
            c.execute("create table t" + str(i) + " (id integer primary key, name text)")
    return str(db)


def test_interrupt_stops_a_running_statement(tmp_path):
    with AgentFrontier.create().open(ConnectionConfig.of("sqlite", {"path": _db(tmp_path)})) as s:
        threading.Timer(0.3, s.interrupt).start()
        t0 = time.monotonic()
        with pytest.raises(AgentFrontierError):
            s.query(QueryRequest(SLOW, Scope.root(), 10, 0, []))
        assert time.monotonic() - t0 < 10
        # the session is still usable afterwards
        assert s.query(QueryRequest("select 1", Scope.root(), 10, 0, [])).rows == [[1]]


def test_interrupt_with_nothing_running_does_nothing(tmp_path):
    with AgentFrontier.create().open(ConnectionConfig.of("sqlite", {"path": _db(tmp_path)})) as s:
        s.interrupt()
        assert s.query(QueryRequest("select 1", Scope.root(), 10, 0, [])).rows == [[1]]


def test_statement_timeout_option_is_the_default_for_operations(tmp_path):
    db = _db(tmp_path)
    c = ConnectionConfig.of("sqlite", {"path": db}).with_options({"statementTimeoutSeconds": "7"})
    with AgentFrontier.create().open(c) as s:
        assert s._proto._default_timeout() == 7  # type: ignore[attr-defined]
    with AgentFrontier.create().open(ConnectionConfig.of("sqlite", {"path": db})) as s:
        assert s._proto._default_timeout() == 0  # type: ignore[attr-defined]


def test_cancelled_run_stops_and_reports_cancelled(tmp_path):
    cancel = Cancellation()
    events: list[str] = []

    def listener(type_: str, data: dict) -> None:
        events.append(type_)
        if type_ == "started":
            cancel.cancel()

    c = ConnectionConfig.of("sqlite", {"path": _db(tmp_path)})
    r = AgentFrontier.create().run(PipelineConfig.of(c, ["metadata"], [{"type": "memory"}]), listener, cancel)
    assert r.status == "CANCELLED"
    assert r.errors == ["run cancelled"]
    assert r.count("dataset") == 0, r.counts
    assert "scope.started" not in events


def test_run_not_cancelled_succeeds(tmp_path):
    c = ConnectionConfig.of("sqlite", {"path": _db(tmp_path)})
    r = AgentFrontier.create().run(PipelineConfig.of(c, ["metadata"], [{"type": "memory"}]), None, Cancellation())
    assert r.status == "SUCCEEDED", r.errors
    assert r.count("dataset") == 3


def test_cancel_interrupts_the_statement_in_flight(tmp_path):
    """A cancel while an operation's statement runs interrupts it, through the session's hook."""
    cancel = Cancellation()
    c = ConnectionConfig.of("sqlite", {"path": _db(tmp_path)})
    with AgentFrontier.create().open(c) as s:
        remove = cancel.on_cancel(s.interrupt)
        threading.Timer(0.3, cancel.cancel).start()
        with pytest.raises(AgentFrontierError):
            s.query(QueryRequest(SLOW, Scope.root(), 10, 0, []))
        remove()
    assert cancel.cancelled


def test_on_cancel_after_cancel_runs_at_once():
    cancel = Cancellation()
    cancel.cancel()
    called = []
    cancel.on_cancel(lambda: called.append(1))
    cancel.cancel()  # a second cancel calls nothing again
    assert called == [1]
