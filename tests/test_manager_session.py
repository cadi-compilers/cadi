"""A restart continues the run's manager session.

The 10-22 provider outage stopped four runs whose manager sessions held
180K-610K tokens of context; the launcher could only open new sessions, each
starting from a stop-audit takeover.  The launcher now records the manager
session it opened (read from the harness's session store, because a killed
attempt never writes its final JSON) and continues it on restart and after a
provider failure, under the engine's ``WORKFLOW_SESSION`` policy.

Run without pytest:  python -m tests.test_manager_session
Run with pytest:     pytest tests/test_manager_session.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import supervisor as sup                    # noqa: E402

SCRIPT = REPO / "zcode" / "manager_session.py"


def _store(rows) -> Path:
    """A session store with the columns the launcher reads."""
    path = Path(tempfile.mkdtemp(prefix="wf-sess-")) / "db.sqlite"
    db = sqlite3.connect(path)
    db.execute("create table session (id text primary key, parent_id text, "
               "directory text not null, time_created integer not null)")
    db.executemany("insert into session values (?, ?, ?, ?)", rows)
    db.commit()
    db.close()
    return path


def _run(store: Path, *args: str) -> str:
    env = dict(os.environ, ZCODE_SESSION_DB=str(store))
    out = subprocess.run([sys.executable, str(SCRIPT), *args], env=env,
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _project() -> str:
    return str(Path(tempfile.mkdtemp(prefix="wf-proj-")).resolve())


def test_the_policy_defaults_to_continue():
    saved = os.environ.pop("WORKFLOW_SESSION", None)
    try:
        assert sup.session_policy() == "continue"
        for value, want in (("fresh", "fresh"), ("ALWAYS", "always"),
                            ("nonsense", "continue"), ("", "continue")):
            os.environ["WORKFLOW_SESSION"] = value
            assert sup.session_policy() == want, value
    finally:
        os.environ.pop("WORKFLOW_SESSION", None)
        if saved is not None:
            os.environ["WORKFLOW_SESSION"] = saved


def test_a_resumed_session_is_not_handed_the_kickoff_again():
    root = Path(_project())
    d = sup.next_prompt(phase="IMPLEMENTATION", root=root, resumed=True)
    assert d["kind"] == "resume" and d["resumed_from"] == "kickoff"
    assert d["prompt"] == sup.RESUMED_SESSION
    assert "same manager session" in d["prompt"]
    assert "never by assuming a lost child finished it" in d["prompt"]


def test_a_resumed_session_still_hears_the_stop_assessment():
    root = Path(_project())
    d = sup.next_prompt(phase="IMPLEMENTATION", root=root, after_stop=True,
                        resumed=True)
    assert d["kind"] == "resume" and d["resumed_from"] == "audit-takeover"
    assert d["prompt"].startswith(sup.RESUMED_SESSION)
    assert sup.AUDIT_TAKEOVER.strip() in d["prompt"]
    killed = sup.next_prompt(phase="IMPLEMENTATION", root=root, timed_out=True,
                             kill_kind="stall", resumed=True)
    assert killed["resumed_from"] == "audit-takeover" and killed["timed_out"]
    assert "killed before it finished" in killed["prompt"]


def test_a_terminal_run_is_not_resumed():
    root = Path(_project())
    d = sup.next_prompt(phase="DONE", root=root, resumed=True)
    assert d["terminal"] is True and d["kind"] == "terminal"


def test_record_takes_the_first_manager_session_of_the_launch():
    project = _project()
    store = _store([
        ("sess_old", None, project, 1_000_000),
        ("sess_other_dir", None, "/elsewhere", 2_000_100),
        ("sess_child", "sess_new", project, 2_000_050),
        ("sess_new", None, project, 2_000_200),
        ("sess_later", None, project, 2_000_900),
    ])
    assert _run(store, "record", project, "2000") == "sess_new"
    record = json.loads((Path(project) / ".zcode-attempts"
                         / "manager-session.json").read_text())
    assert record["session"] == "sess_new"
    assert _run(store, "get", project) == "sess_new"


def test_nothing_is_recorded_before_the_session_exists():
    project = _project()
    store = _store([("sess_old", None, project, 1_000_000)])
    assert _run(store, "record", project, "2000") == ""
    assert not (Path(project) / ".zcode-attempts" / "manager-session.json").exists()
    assert _run(store, "get", project) == ""


def test_a_recording_the_store_no_longer_holds_is_not_continued():
    project = _project()
    store = _store([("sess_a", None, project, 1_000_000)])
    assert _run(store, "set", project, "sess_a") == "sess_a"
    assert _run(store, "get", project) == "sess_a"
    # a re-cloned runtime: the same project, a store without that session
    assert _run(_store([]), "get", project) == ""
    # a child session, or another project's, cannot be pinned
    store = _store([("sess_a", None, project, 1),
                    ("sess_c", "sess_a", project, 2),
                    ("sess_x", None, "/elsewhere", 3)])
    assert _run(store, "set", project, "sess_c") == ""
    assert _run(store, "set", project, "sess_x") == ""
    assert _run(store, "get", project) == "sess_a"


def test_a_missing_store_never_fails_the_launcher():
    project = _project()
    missing = Path(tempfile.mkdtemp(prefix="wf-sess-")) / "absent.sqlite"
    assert _run(missing, "get", project) == ""
    assert _run(missing, "record", project, "0") == ""
    assert _run(missing, "set", project, "sess_a") == ""


def test_the_launcher_executes_the_policy():
    script = (REPO / "docker" / "run-workflow.sh").read_text()
    for marker in ("session_policy", "zcode/manager_session.py",
                   '--resume "$attempt_resume"', "--resumed",
                   'manager_session record "$attempt_started"',
                   'manager_session set "$last_good_session"',
                   "WORKFLOW_RESUME_SESSION", ".zcode-attempts/prev-",
                   # a resumed session's last activity is from before the
                   # restart; the stall rule must not count that idle time
                   '[ "$age" -gt $(( now - attempt_started )) ]'):
        assert marker in script, "the launcher lost session continuation: " + marker
    run = (REPO / "docker" / "run.sh").read_text()
    for name in ("WORKFLOW_SESSION", "WORKFLOW_RESUME_SESSION"):
        assert f"-e {name}=${name}" in run, f"run.sh does not forward {name}"


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
