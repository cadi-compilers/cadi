"""Link task invocations to the zcode sessions that ran them (read-only).

Why: the invocation ledger recorded zero duration and zero usage for every
attempt and could not say which session ran which attempt, so nobody could tell
a slow task from a stuck one or price a wait from history.  zcode keeps every
subagent session in its own SQLite database; the engine reads it read-only
(``mode=ro``) and copies the facts it needs into the ledger:

- the session is the subagent session whose title starts with the worker's
  bootstrap line ("You are a fresh task worker for T050 (attempt 3).") and that
  started after the invocation did;
- usage is the sum of that session's ``turn_usage`` rows.

Everything here is best effort: a missing database, another schema or a locked
file yields nothing and never fails the caller.
"""
from __future__ import annotations

import datetime
import os
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

DEFAULT_DB = "~/.zcode/cli/db/db.sqlite"
WINDOW_BEFORE_MS = 120_000


def db_path() -> Path:
    return Path(os.path.expanduser(os.environ.get("ZCODE_DB") or DEFAULT_DB))


def _connect() -> Optional[sqlite3.Connection]:
    path = db_path()
    if not path.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return None


def _epoch_ms(iso: str) -> Optional[int]:
    try:
        moment = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return int(moment.timestamp() * 1000)


def find_session(conn: sqlite3.Connection, task_id: str, attempt: int,
                 started_at: str) -> Optional[Dict[str, object]]:
    start = _epoch_ms(started_at)
    if start is None:
        return None
    title = f"You are a fresh task worker for {task_id} (attempt {attempt})."
    row = conn.execute(
        "SELECT id, time_created, time_updated FROM session "
        "WHERE id LIKE 'sess_subagent_%' AND title LIKE ? AND time_created >= ? "
        "ORDER BY time_created ASC LIMIT 1",
        (title.replace("%", "\\%") + "%", start - WINDOW_BEFORE_MS)).fetchone()
    if row is None:
        return None
    session_id, created, updated = row
    usage = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), "
        "COALESCE(SUM(tool_call_count),0), COALESCE(SUM(cache_read_input_tokens),0) "
        "FROM turn_usage WHERE session_id = ?", (session_id,)).fetchone()
    turns, tokens_in, tokens_out, tools, cached = usage
    return {"session_id": session_id,
            "agent_id": session_id[len("sess_subagent_"):],
            "wall_seconds": round(max(0, (updated or created) - created) / 1000, 1),
            "turns": int(turns), "input_tokens": int(tokens_in),
            "output_tokens": int(tokens_out), "tool_calls": int(tools),
            "cache_read_tokens": int(cached)}


def link(engine, invocation_ids: Optional[List[str]] = None) -> List[Dict[str, object]]:
    """Fill session id and usage into ledger rows that lack them."""
    from .task_worker import TaskLog
    conn = _connect()
    if conn is None:
        return []
    linked = []
    try:
        log = TaskLog(engine.ws)
        for inv in log.invocations():
            if invocation_ids is not None and inv.id not in invocation_ids:
                continue
            if inv.child_session_id and inv.wall_seconds:
                continue
            try:
                found = find_session(conn, inv.task_id, inv.attempt, inv.started_at)
            except sqlite3.Error:
                return linked
            if not found:
                continue
            inv.child_session_id = inv.child_session_id or str(found["session_id"])
            inv.agent_id = inv.agent_id or str(found["agent_id"])
            inv.wall_seconds = float(found["wall_seconds"])
            inv.turns = int(found["turns"])
            inv.input_tokens = int(found["input_tokens"])
            inv.output_tokens = int(found["output_tokens"])
            inv.usage = dict(inv.usage or {}, tool_calls=found["tool_calls"],
                             cache_read_tokens=found["cache_read_tokens"], source="zcode-db")
            log.log_invocation(inv)
            linked.append({"invocation": inv.id, **found})
    finally:
        conn.close()
    return linked
