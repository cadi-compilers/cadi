"""Attempt liveness is scoped to the attempt, not to the machine.

The first watchdog asked "what is the newest of the project state file and
every session file under ``~/.zcode/cli/rollout``" — a machine-global
directory into which every child of every run writes its own session file.
Two consequences, both observed on the twin runs of one machine: a child's
activity keeps the parent's stall clock alive, and with two runs concurrent
neither run's stall detection can ever fire, because whichever run is busy
refreshes the other's clock too.  The rule tested whether anything was
happening anywhere, not whether *this attempt* still lived.

``compiler_agent/liveness.py`` narrows the scope: the project tree (which
only this run writes, minus ``.git`` and ``.zcode-attempts`` — the
watchdog's own bookkeeping must not keep the watchdog alive) plus session
files the launcher explicitly attributes to this attempt.  The supervisor
records those at attempt start and passes them to the new ``liveness``
command; it no longer globs the shared directory.

The two default budgets also move, on measurement rather than taste: the
longest single delegation across the four recorded runs' 17 delegations was
**85.2 minutes** (a planning task), which the old 90-minute stall default
cleared by 4.8 minutes, and the progress rule compares git HEAD while a
whole delegation lands no commit (the engine commits at task-lifecycle
boundaries) — so stall 5400 -> 10800 and progress 7200 -> 14400.

Run without pytest:  python -m tests.test_liveness
Run with pytest:     pytest tests/test_liveness.py
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import liveness, supervisor               # noqa: E402


def _touch(path: Path, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    os.utime(path, (mtime, mtime))
    return path


# ---------------------------------------------------------------------------
# the scope of activity_age
# ---------------------------------------------------------------------------

def test_a_sibling_runs_activity_does_not_keep_a_quiet_attempt_alive():
    """The core regression: two projects, one shared session directory.

    A is quiet (everything it owns is old); B is busy (its tree and its
    session files are fresh).  Under the old global glob, B's fresh session
    file answered for A and A's stall rule never fired.
    """
    base = Path(os.environ.get("TMPDIR", "/tmp")) / f"liveness-{os.getpid()}"
    a, b = base / "project-a", base / "project-b"
    shared = base / "rollout"
    now = time.time()
    _touch(a / "chip.md", now - 10_000)
    _touch(b / "chip.md", now - 10_000)
    _touch(a / "compiler" / "frontend.py", now - 10_000)
    _touch(a / "session-a.jsonl", now - 10_000)          # A's own session: quiet
    _touch(b / "compiler" / "backend.py", now - 5)       # B works ...
    _touch(shared / "session-b.jsonl", now - 5)          # ... and writes sessions
    try:
        age = liveness.activity_age(a, session_paths=[a / "session-a.jsonl"],
                                    now=now)
        assert age > 9_000, (
            f"A's liveness was refreshed by something it does not own "
            f"(age {age:.0f}s); a sibling run kept a quiet attempt alive")
        # and B's own view of itself is fresh, so the scoping is not just
        # "everything looks old"
        b_age = liveness.activity_age(b, session_paths=[shared / "session-b.jsonl"],
                                      now=now)
        assert b_age < 60, b_age
    finally:
        import shutil
        shutil.rmtree(base, ignore_errors=True)


def test_watchdog_bookkeeping_does_not_keep_the_attempt_alive():
    """Only ``.git`` / ``.zcode-attempts`` changes must not count as life —
    the supervisor writes there itself (attempt recordings, commits)."""
    base = Path(os.environ.get("TMPDIR", "/tmp")) / f"liveness2-{os.getpid()}"
    a = base / "project"
    now = time.time()
    _touch(a / "chip.md", now - 10_000)
    _touch(a / "compiler" / "frontend.py", now - 10_000)
    _touch(a / ".git" / "HEAD", now - 5)                 # fresh, but bookkeeping
    _touch(a / ".zcode-attempts" / "attempt-1.json", now - 5)
    try:
        age = liveness.activity_age(a, now=now)
        assert age > 9_000, (
            f"the watchdog's own bookkeeping refreshed the clock (age "
            f"{age:.0f}s)")
    finally:
        import shutil
        shutil.rmtree(base, ignore_errors=True)


def test_a_child_writing_in_the_tree_refreshes_activity():
    """The counter-example that makes the scoping safe: a long quiet child
    that writes its work into the project tree must not be killed."""
    base = Path(os.environ.get("TMPDIR", "/tmp")) / f"liveness3-{os.getpid()}"
    a = base / "project"
    now = time.time()
    _touch(a / "chip.md", now - 10_000)
    _touch(a / "compiler" / "lowered_output.txt", now - 5)   # the child's work
    try:
        age = liveness.activity_age(a, now=now)
        assert age < 60, age
    finally:
        import shutil
        shutil.rmtree(base, ignore_errors=True)


def test_an_unreadable_tree_is_alive_rather_than_dead():
    """The caller is a watchdog: when nothing can be read, "cannot prove
    liveness" must not become "prove death" -- the old bash rule printed 0
    for an empty result, and the age must fail the same safe way, or an I/O
    hiccup kills a working attempt three hours later."""
    assert liveness.activity_age("/nonexistent-root-xyz") == 0.0
    assert liveness.activity_age("/nonexistent-root-xyz",
                                 session_paths=["/also-gone.jsonl"]) == 0.0


def test_the_liveness_command_reads_the_passed_sessions():
    """The supervisor's actual call path: the CLI takes explicit session
    paths; the age is driven by what was passed, and a shared directory is
    never globbed from inside the engine."""
    from compiler_agent import cli
    base = Path(os.environ.get("TMPDIR", "/tmp")) / f"liveness4-{os.getpid()}"
    a = base / "project"
    now = time.time()
    _touch(a / "chip.md", now - 10_000)
    # pre-create the state dir and its lock file with an old mtime, so the
    # CLI call itself creates nothing fresh in the tree it is about to measure
    _touch(a / "docs" / "compiler-agent" / "state.lock", now - 10_000)
    own = _touch(base / "own-session.jsonl", now - 240)
    _touch(base / "foreign-session.jsonl", now - 5)   # never passed: no effect
    saved = os.environ.get("COMPILER_AGENT_VCS")
    os.environ["COMPILER_AGENT_VCS"] = "0"
    try:
        import io
        import json
        from contextlib import redirect_stdout
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            rc = cli.main(["--root", str(a), "--json", "liveness",
                           "--session", str(own)])
        assert rc == 0, buffer.getvalue()
        out = json.loads(buffer.getvalue())
        # the passed session is the newest thing in scope: ~240s, not the
        # foreign file's ~5s and not the tree's 10_000s
        assert 230 <= out["activity_age_s"] <= 260, out
        # the launcher compares this against its budgets with shell integer
        # tests (`[ "$age" -ge ... ]`); a JSON float made every one of them
        # error out and the stall rule silently never fired
        assert isinstance(out["activity_age_s"], int), out
        assert "." not in str(out["activity_age_s"]), out
    finally:
        if saved is None:
            os.environ.pop("COMPILER_AGENT_VCS", None)
        else:
            os.environ["COMPILER_AGENT_VCS"] = saved
        import shutil
        shutil.rmtree(base, ignore_errors=True)


# ---------------------------------------------------------------------------
# the budgets, sized by measurement
# ---------------------------------------------------------------------------

def test_the_stall_budget_clears_the_longest_measured_delegation():
    """The longest measured single delegation is 85.2 minutes (51xx seconds);
    the old 5400s default cleared it by 4.8 minutes.  3 hours clears it."""
    assert supervisor.ATTEMPT_STALL_SECONDS == 10800
    assert supervisor.ATTEMPT_STALL_SECONDS > 86 * 60
    assert supervisor.attempt_stall() == 10800


def test_the_progress_budget_clears_a_whole_no_commit_delegation():
    assert supervisor.ATTEMPT_PROGRESS_SECONDS == 14400
    assert supervisor.attempt_progress() == 14400


def test_the_budget_env_overrides_still_apply():
    previous = {key: os.environ.get(key) for key in
                ("WORKFLOW_ATTEMPT_STALL", "WORKFLOW_ATTEMPT_PROGRESS",
                 "WORKFLOW_ATTEMPT_TIMEOUT")}
    try:
        os.environ["WORKFLOW_ATTEMPT_STALL"] = "60"
        assert supervisor.attempt_stall() == 60
        os.environ["WORKFLOW_ATTEMPT_STALL"] = "0"
        assert supervisor.attempt_stall() == 0          # 0 disables the rule
        os.environ["WORKFLOW_ATTEMPT_STALL"] = "not-a-number"
        assert supervisor.attempt_stall() == 10800      # unparseable: default
        os.environ["WORKFLOW_ATTEMPT_PROGRESS"] = "120"
        assert supervisor.attempt_progress() == 120
        os.environ["WORKFLOW_ATTEMPT_PROGRESS"] = "0"
        assert supervisor.attempt_progress() == 0
        os.environ["WORKFLOW_ATTEMPT_TIMEOUT"] = "0"
        assert supervisor.attempt_timeout() == 0        # no wall-clock cap stays
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
