"""Invocations are linked to the zcode sessions that ran them (read-only)."""
import datetime
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from compiler_agent import zcode_link  # noqa: E402
from compiler_agent.task_worker import TaskLog  # noqa: E402
from tests.test_task_worker import worker_project  # noqa: E402


def fake_db(path, title, created_ms):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE session (id TEXT, title TEXT, time_created INTEGER, time_updated INTEGER)")
    conn.execute("CREATE TABLE turn_usage (session_id TEXT, input_tokens INTEGER, output_tokens INTEGER, "
                 "tool_call_count INTEGER, cache_read_input_tokens INTEGER)")
    conn.execute("INSERT INTO session VALUES (?, ?, ?, ?)",
                 ("sess_subagent_agent_x1", title, created_ms, created_ms + 90_000))
    conn.execute("INSERT INTO session VALUES (?, ?, ?, ?)",
                 ("sess_subagent_agent_old", title, created_ms - 3_600_000, created_ms - 3_000_000))
    for tokens in (1000, 2000):
        conn.execute("INSERT INTO turn_usage VALUES (?, ?, ?, ?, ?)",
                     ("sess_subagent_agent_x1", tokens, 10, 3, 5))
    conn.commit()
    conn.close()


def test_an_attempt_is_linked_to_its_session(tmp_path, monkeypatch):
    eng = worker_project()
    directive = eng.build_task_input("T001")
    inv = next(i for i in TaskLog(eng.ws).invocations() if i.id == directive["invocation_id"])
    start = zcode_link._epoch_ms(inv.started_at)
    db = tmp_path / "db.sqlite"
    fake_db(db, f"You are a fresh task worker for T001 (attempt {inv.attempt}). Your en...", start + 1000)
    monkeypatch.setenv("ZCODE_DB", str(db))
    linked = zcode_link.link(eng)
    assert len(linked) == 1
    row = next(i for i in TaskLog(eng.ws).invocations() if i.id == inv.id)
    assert row.child_session_id == "sess_subagent_agent_x1" and row.agent_id == "agent_x1"
    assert row.wall_seconds == 90.0 and row.input_tokens == 3000 and row.turns == 2


def test_no_database_is_not_an_error(tmp_path, monkeypatch):
    eng = worker_project()
    monkeypatch.setenv("ZCODE_DB", str(tmp_path / "missing.sqlite"))
    assert zcode_link.link(eng) == []
