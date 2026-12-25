"""The wait after a delegation: priced by the engine, disciplined in prose.

A recorded run's manager held a background handle for a 37-minute planning
delegation with two wait primitives available — read the child's output
(returns "等待超时") and `sleep` — and no number for "how long should I
wait".  It slept 570 seconds, timed out three times, and treated each
timeout as an event.  Nothing priced the wait: profile, prompt, description
and background were all engine decisions, and the wait was the manager's to
guess.  Two fixes, tested here:

- **the wait is priced** (`dispatch.wait_policy`): from the project's own
  finished delegations, per capability — first check at max(p50, 600s),
  re-check every 600s, give up after 3 x p90; with under three samples the
  built-in floor stands in (nothing measured finished inside 15 minutes).
  The block rides every delegation directive, so a manager that does wait in
  the background waits on engine numbers.
- **the prose stops licensing polling**: five prompt-layer files and the
  per-turn overlay all said "do not poll", and two of them simultaneously
  granted inspection "on a reported timeout/error" — the model read its wait
  timeout, matched it to that clause, and polled.  Every instruction now
  says a wait timeout is not an event, and no sentence grants anything on
  one.

Run without pytest:  python -m tests.test_wait_discipline
Run with pytest:     pytest tests/test_wait_discipline.py
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import dispatch                       # noqa: E402
from tests.test_task_worker import worker_project        # noqa: E402

#: The prompt layer a manager reads while a delegation runs.  The overlay is
#: injected every turn; the commands are what it opens when delegating.
WAIT_DOCS = [
    REPO / ".zcode" / "commands" / "task-delegate.md",
    REPO / ".zcode" / "commands" / "review-delegate.md",
    REPO / ".zcode" / "commands" / "debug-delegate.md",
    REPO / ".zcode" / "commands" / "audit-delegate.md",
    REPO / ".zcode" / "commands" / "workflow-run.md",
    REPO / "zcode" / "status_context.py",
]

#: A sentence that names a timeout while granting something ("an exception",
#: "only on/if/when ...") is the permission the recorded run acted on.  The
#: wait-timeout sentences must stand alone: the timeout is not an event.
_FORBIDDEN_WITH_TIMEOUT = re.compile(
    r"(?is)\b(exception|only on|only if|only when)\b")


def _sentences(text: str):
    """Line- and sentence-bounded segments: a grant must not share either
    with a timeout mention."""
    for line in text.splitlines():
        for part in re.split(r"(?<=[.!?;])\s+", line):
            if part.strip():
                yield part


# ---------------------------------------------------------------------------
# B3: the prose
# ---------------------------------------------------------------------------

def test_every_wait_instruction_says_a_timeout_is_not_an_event():
    for path in WAIT_DOCS:
        text = " ".join(path.read_text().split())
        assert "not an event" in text, (
            f"{path.name} never states the rule the recorded run needed: a "
            "wait timeout means the child is still running")


def test_no_instruction_grants_anything_on_a_timeout():
    offenders = []
    for path in WAIT_DOCS:
        text = path.read_text()
        for segment in _sentences(text):
            if "timeout" in segment.lower() and \
                    _FORBIDDEN_WITH_TIMEOUT.search(segment):
                offenders.append(f"{path.name}: {segment.strip()[:100]}")
    assert not offenders, (
        "a sentence still grants something on a timeout -- the recorded run "
        "matched its wait timeout to exactly this clause and polled: "
        + " | ".join(offenders))


def test_the_task_dispatch_carries_the_wait_discipline():
    """The directive is what the manager demonstrably reads; the skill's
    paragraph it demonstrably skips.  The rule rides both channels."""
    eng = worker_project()
    result = eng.build_task_input("T001")
    assert "not an event" in result["on_return"]
    assert "re-enter the wait" in result["on_return"]


# ---------------------------------------------------------------------------
# B2: the wait is priced, not guessed
# ---------------------------------------------------------------------------

def _write_history(root: Path, durations):
    """A project whose coding delegations finished with the given durations
    (seconds), oldest first, in the ledger the policy reads."""
    base = root / "docs" / "compiler-agent"
    base.mkdir(parents=True, exist_ok=True)
    state = json.loads((base / "PROJECT_STATE.json").read_text())
    if not any(t.get("id") == "T001" for t in state.get("tasks") or []):
        state.setdefault("tasks", []).append(
            {"id": "T001", "capability": "coding", "status": "DONE"})
    (base / "PROJECT_STATE.json").write_text(json.dumps(state))
    start = datetime(2026, 10, 15, 9, 0, 0)
    with (base / "TASK_INVOCATIONS.jsonl").open("w") as fh:
        for i, seconds in enumerate(durations, start=1):
            began = start + timedelta(minutes=10 * i)
            row = {"id": f"WTI{i:03d}", "task_id": "T001",
                   "started_at": began.isoformat(),
                   "finished_at": (began + timedelta(seconds=seconds)).isoformat()}
            fh.write(json.dumps(row) + "\n")


def test_the_wait_block_is_priced_from_the_projects_own_history():
    eng = worker_project()
    # four finished coding delegations: 1200, 1800, 2400, 3600 seconds
    _write_history(eng.ws.root, [1200, 1800, 2400, 3600])
    policy = dispatch.wait_policy(eng.ws.root, "coding")
    assert policy["first_check_after_s"] == 1800, policy   # p50
    assert policy["interval_s"] == 600, policy
    assert policy["give_up_after_s"] == 3 * 3600, policy   # 3 x p90
    assert "not an event" in policy["on_wait_timeout"], policy


def test_the_wait_block_falls_back_to_the_built_in_floor():
    eng = worker_project()                       # no finished invocations
    for capability, expected in (("analysis", 1200), ("planning", 1200),
                                 ("coding", 1200), ("review", 1200),
                                 ("", 1200)):
        policy = dispatch.wait_policy(eng.ws.root, capability)
        assert policy["first_check_after_s"] == expected, (capability, policy)
        assert policy["interval_s"] == 600, capability
        assert policy["give_up_after_s"] == 7200, capability  # 3 x (2 x floor)
    # and a short history is not statistics: two samples still take the floor
    _write_history(eng.ws.root, [300, 400])
    policy = dispatch.wait_policy(eng.ws.root, "coding")
    assert policy["first_check_after_s"] == 1200, policy


def test_one_delegation_is_one_sample_no_matter_how_many_rows_it_spans():
    """The ledger is append-only: one invocation spans a start row, heartbeat
    rows and a finish row.  A reader that counts rows instead of invocations
    prices the wait by write frequency, not duration -- the median of
    [600, 600, 1200, 2400] is 600 where the delegations' median is 1200."""
    eng = worker_project()
    _write_history(eng.ws.root, [600, 1200, 2400])
    ledger = eng.ws.root / "docs" / "compiler-agent" / "TASK_INVOCATIONS.jsonl"
    with ledger.open("a") as fh:                 # a heartbeat re-row for WTI001
        fh.write(json.dumps({
            "id": "WTI001", "task_id": "T001",
            "started_at": "2026-10-15T09:10:00",
            "finished_at": "2026-10-15T09:20:00"}) + "\n")
    policy = dispatch.wait_policy(eng.ws.root, "coding")
    assert policy["first_check_after_s"] == 1200, policy   # the real p50


def test_every_delegation_directive_carries_a_wait_block():
    """Task, review, debug and audit: the manager that waits in the
    background waits on engine numbers, whatever it delegated."""
    from tests.test_compiler_agent import (
        add_slice_and_core, drive_to_planning, make_project, review_pass,
    )
    eng = worker_project()
    task_dispatch = eng.build_task_input("T001")
    assert set(task_dispatch["wait"]) == {
        "first_check_after_s", "interval_s", "give_up_after_s",
        "max_single_wait_s", "on_wait_timeout"}, task_dispatch["wait"]
    assert task_dispatch["wait"]["max_single_wait_s"] <= 240
    # ... and it stays small: the directive's whole point is its byte budget
    assert len(json.dumps(task_dispatch["wait"])) < 400

    review_eng = drive_to_planning(make_project())
    from tests.test_plan_revision import submit_revision
    pid = submit_revision(review_eng).id
    review_eng.start_task(pid)
    add_slice_and_core(review_eng)
    review_pass(review_eng)
    review_eng.complete_task(pid, evidence="plan authored")
    review_dispatch = review_eng.build_review_bundle()
    assert review_dispatch["wait"]["first_check_after_s"] >= 600

    debug_dispatch = eng.build_debug_bundle("T002")
    assert "wait" in debug_dispatch and debug_dispatch["wait"]["interval_s"] == 600

    audit_dispatch = eng.build_audit_bundle(trigger="drive")
    assert "wait" in audit_dispatch and audit_dispatch["wait"]["interval_s"] == 600


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
