"""Attempts that look alive in the ledger but are not running.

Two failures from a real run, both found only by the human:

* **Dispatched, never spawned.** The manager called ``workflow_dispatch`` for
  three tasks (the engine marked them RUNNING and made their worktrees) but
  never made the Agent calls; the run then waited five hours for reports that
  could not come.  The engine knows: the spawn directive in
  ``PENDING_SPAWN.json`` stays unconsumed (``spawn_guard`` stamps
  ``consumed_at`` when the Agent call goes through).
* **Silent workers.** A worker whose session was closed by accident kept its
  attempt "in flight" for good.  The engine checks the attempt's own traces:
  the linked zcode child session's last update (read-only database) and the
  newest change in its worktree.

Both are read-only views: the brief lists them as open loops with the action,
and the stop guard holds a manager that ends its turn with an unspawned
directive.  Recovery stays the existing path (spawn it, or confirm the exit and
``reconcile-running`` / redispatch).
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional

#: An attempt with no observable activity for this long is reported silent.
SILENT_AFTER_S = int(os.environ.get("COMPILER_WORKFLOW_SILENT_AFTER_S", "1800"))
#: Non-task directives (review/debug/audit) older than this are not chased.
DIRECTIVE_HORIZON_S = 6 * 3600


def _epoch(iso: str) -> Optional[float]:
    if not iso:
        return None
    try:
        moment = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        # The engine writes local wall-clock stamps without an offset.
        return time.mktime(moment.timetuple())
    return moment.timestamp()


def unspawned(engine, now: Optional[float] = None) -> List[Dict[str, object]]:
    """Spawn directives the manager received but never used."""
    from .dispatch import PENDING_SPAWN_FILE
    from .task_worker import TaskLog
    now = time.time() if now is None else now
    path = engine.ws.state_dir / PENDING_SPAWN_FILE
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    queue = data.get("queue") if isinstance(data.get("queue"), list) else [data]
    open_ids = {inv.id: inv for inv in TaskLog(engine.ws).invocations() if not inv.finished_at}
    rows = []
    seen = set()
    for row in queue:
        if not isinstance(row, dict) or row.get("consumed_at") or not row.get("ref"):
            continue
        ref = str(row["ref"])
        if ref in seen:
            continue
        seen.add(ref)
        written = _epoch(str(row.get("written_at") or ""))
        age = round(now - written) if written else None
        if row.get("channel") == "task":
            inv = open_ids.get(ref)
            if inv is None:
                continue                      # closed since: nothing to chase
            task = inv.task_id
        else:
            if age is None or age > DIRECTIVE_HORIZON_S:
                continue
            task = ""
        rows.append({k: v for k, v in {"ref": ref, "channel": row.get("channel"),
                                       "task": task, "age_s": age}.items() if v not in (None, "")})
    return rows


def _worktree_activity(worktree: str) -> Optional[float]:
    """Newest observable change in an attempt's worktree (edit or commit)."""
    tree = Path(worktree)
    if not tree.is_dir():
        return None
    newest = None
    try:
        status = subprocess.run(["git", "-C", str(tree), "status", "--porcelain", "-z",
                                 "--untracked-files=all"], capture_output=True, timeout=15).stdout
        for entry in status.split(b"\0"):
            name = entry[3:].decode("utf-8", "replace") if len(entry) > 3 else ""
            if not name:
                continue
            try:
                mtime = (tree / name).stat().st_mtime
            except OSError:
                continue
            newest = mtime if newest is None else max(newest, mtime)
        commit = subprocess.run(["git", "-C", str(tree), "log", "-1", "--format=%ct"],
                                capture_output=True, text=True, timeout=15).stdout.strip()
        if commit.isdigit():
            newest = float(commit) if newest is None else max(newest, float(commit))
    except (OSError, subprocess.SubprocessError):
        return newest
    return newest


def _session_activity(task_id: str, attempt: int, started_at: str,
                      session_id: str = "") -> Optional[float]:
    """Last update of the attempt's zcode child session, read-only; None when unknown."""
    from . import zcode_link
    conn = zcode_link._connect()
    if conn is None:
        return None
    try:
        sid = session_id
        if not sid:
            found = zcode_link.find_session(conn, task_id, attempt, started_at)
            sid = str(found["session_id"]) if found else ""
        if not sid:
            return None
        row = conn.execute("SELECT MAX(time_updated) FROM message WHERE session_id = ?",
                           (sid,)).fetchone()
        last = row[0] if row and row[0] else None
        if last is None:
            row = conn.execute("SELECT time_updated FROM session WHERE id = ?", (sid,)).fetchone()
            last = row[0] if row else None
        return float(last) / 1000.0 if last else None
    except Exception:
        return None
    finally:
        conn.close()


def silent_attempts(engine, now: Optional[float] = None,
                    threshold_s: int = SILENT_AFTER_S) -> List[Dict[str, object]]:
    """Open attempts with no session or worktree activity for ``threshold_s``."""
    from .task_worker import TaskLog
    now = time.time() if now is None else now
    pending = {row["ref"] for row in unspawned(engine, now)}
    rows = []
    for inv in TaskLog(engine.ws).invocations():
        if inv.finished_at or inv.id in pending:
            continue                          # unspawned is reported on its own
        started = _epoch(inv.started_at)
        if started is None or now - started < threshold_s:
            continue
        marks = [started]
        session = _session_activity(inv.task_id, inv.attempt, inv.started_at,
                                    getattr(inv, "child_session_id", "") or "")
        if session:
            marks.append(session)
        if inv.worktree:
            tree = _worktree_activity(inv.worktree)
            if tree:
                marks.append(tree)
        quiet = now - max(marks)
        if quiet >= threshold_s:
            rows.append({"invocation": inv.id, "task": inv.task_id, "attempt": inv.attempt,
                         "silent_s": round(quiet), "session_seen": bool(session)})
    return rows
