#!/usr/bin/env python3
"""Record and find the manager session a headless zcode launcher opened.

    manager_session.py record <project> <since-epoch>   # after a fresh launch
    manager_session.py get    <project>                 # the session to continue
    manager_session.py set    <project> <session-id>    # pin / restore one

A restart continues the run's manager session only if the launcher knows its
id, and the harness's final JSON (``sessionId``) is written only when an
attempt *returns*: an attempt killed by the watchdog, by a container stop or
by a provider outage leaves it empty.  So the id is read from the harness's
session store as soon as the attempt has opened it -- the earliest top-level
session for the project directory created since the launch -- and recorded in
``.zcode-attempts/manager-session.json``.

``get`` prints the recorded id only while the store still holds it as a
top-level session of this project directory (a re-cloned runtime, or a
recording from another directory, yields nothing: the launcher then opens a
new session); ``set`` refuses an id the store does not hold the same way.
Every command prints the id, or nothing; none of them fails the launcher.

The store is ``$HOME/.zcode/cli/db/db.sqlite`` (``ZCODE_SESSION_DB``
overrides it).  It is only read here.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ATTEMPTS_DIRNAME = ".zcode-attempts"
RECORD_NAME = "manager-session.json"


def _store() -> Path:
    override = os.environ.get("ZCODE_SESSION_DB", "").strip()
    if override:
        return Path(override)
    return Path(os.environ.get("HOME", "")) / ".zcode" / "cli" / "db" / "db.sqlite"


def _query(sql: str, args: tuple) -> list:
    path = _store()
    if not path.is_file():
        return []
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return []


def _record_path(project: str) -> Path:
    return Path(project) / ATTEMPTS_DIRNAME / RECORD_NAME


def is_manager_session(project: str, session: str) -> bool:
    rows = _query("select 1 from session where id = ? and directory = ? "
                  "and (parent_id is null or parent_id = '')",
                  (session, project))
    return bool(rows)


def opened_since(project: str, since_epoch: float) -> str:
    rows = _query("select id from session where directory = ? "
                  "and (parent_id is null or parent_id = '') "
                  "and time_created >= ? order by time_created limit 1",
                  (project, int(since_epoch * 1000)))
    return str(rows[0][0]) if rows else ""


def write(project: str, session: str) -> str:
    path = _record_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"session": session,
                               "recorded_at": int(time.time())}) + "\n")
    tmp.replace(path)
    return session


def recorded(project: str) -> str:
    try:
        session = str(json.loads(_record_path(project).read_text()).get("session") or "")
    except (OSError, ValueError, AttributeError):
        return ""
    return session if session and is_manager_session(project, session) else ""


def main(argv: list) -> int:
    if len(argv) < 2 or argv[0] not in ("record", "get", "set"):
        sys.stderr.write(__doc__)
        return 2
    command, project = argv[0], str(Path(argv[1]).resolve())
    out = ""
    try:
        if command == "get":
            out = recorded(project)
        elif command == "record" and len(argv) == 3:
            session = opened_since(project, float(argv[2]))
            out = write(project, session) if session else ""
        elif command == "set" and len(argv) == 3:
            if argv[2] and is_manager_session(project, argv[2]):
                out = write(project, argv[2])
    except (OSError, ValueError):
        out = ""
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
