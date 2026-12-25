"""The manager's context budget, computed rather than hoped for.

The manager's context is the binding constraint on a run.  Measured on these
fixtures before the change, it absorbed **139,650 characters (~34,912 tokens)
per task** and had no use for any of it: ``workflow_next`` returned the fully
reconstructed worker context (68,235 chars), ``workflow_task_input`` then
returned the whole bundle again (71,415), the two overlapped because both
carry the routed knowledge, and the manager re-emitted ``system_prompt +
prompt`` verbatim as the Agent-tool argument -- paying a third time.  A plan
review was 95,814 characters on a six-task fixture.  Across the ~104
delegations of a 94-task run that is ~3.6M tokens, so the manager compacted
repeatedly and lost its own working state each time.

These tests make the budget a property the suite enforces.  They are about
**what reaches a manager**, so they measure the tool-facing result: the
engine still builds the full bundle, and the worker still receives every
character of it -- it simply stops travelling through a context that cannot
use it.

Run without pytest:  python -m tests.test_manager_budget
Run with pytest:     pytest tests/test_manager_budget.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import dispatch                        # noqa: E402
from tests.test_task_worker import worker_project          # noqa: E402
from tests.test_review_delegation import review_project    # noqa: E402

#: The declared cap on each manager-facing payload, in characters.  A cap is
#: a declaration the project stands behind, not a measurement: it is loose
#: enough that a longer goal or one more path does not fail the suite, and
#: tight enough that re-inlining a bundle does.
CAPS = {
    "next": 4_000,
    "task-dispatch": 4_000,
    "review-input": 4_000,
    "status": 8_000,
}

#: The whole-run budget: 94 implementation tasks plus the phase, review and
#: audit delegations.  The window is 1M tokens and context stays lossless
#: below ~700K, so that is the bar -- about four characters per token.
DELEGATIONS_PER_RUN = 104
RUN_BUDGET_CHARS = 700_000 * 4


def handle(result: dict) -> dict:
    """What a manager actually receives: the directive, not the payload."""
    out = dict(result)
    out.pop("bundle", None)
    return out


def size(result: dict) -> int:
    return len(json.dumps(handle(result), default=str))


# ---------------------------------------------------------------------------
# per-tool caps
# ---------------------------------------------------------------------------

def test_next_returns_a_handle_not_a_context():
    eng = worker_project()
    result = eng.next()
    assert "context" not in result, "the manager must not receive the context"
    assert size(result) < CAPS["next"], size(result)
    # it still says what to do next, which is the only reason to call it
    assert result["task"]["id"]
    assert result["worker_profile"]
    assert "delegate" in result["next_action"]


def test_next_with_context_is_still_available_for_a_human():
    """The counter-example: inspecting a task by hand must not be broken."""
    eng = worker_project()
    full = eng.next(with_context=True)
    assert len(full["context"]) > 10_000
    # ... and it is enormously larger, which is the whole point
    assert len(full["context"]) > 5 * size(eng.next())


def test_task_dispatch_hands_over_a_directive_and_two_paths():
    eng = worker_project()
    result = eng.build_task_input("T001")
    assert size(result) < CAPS["task-dispatch"], size(result)
    directive = handle(result)
    for absent in ("input", "system_prompt", "prompt"):
        assert absent not in directive, absent
    for key in ("input_path", "system_path", "prompt_path"):
        path = eng.ws.root / directive[key]
        assert path.is_file() and path.stat().st_size > 0, key


def test_review_dispatch_hands_over_a_directive_and_two_paths():
    eng = review_project()
    result = eng.build_review_bundle()
    assert size(result) < CAPS["review-input"], size(result)
    directive = handle(result)
    for absent in ("input", "system_prompt", "prompt"):
        assert absent not in directive, absent
    for key in ("system_path", "prompt_path"):
        assert (eng.ws.root / directive[key]).is_file(), key


def test_status_stays_a_summary_as_the_dag_grows():
    """It was already a summary; this keeps it one."""
    from compiler_agent.model import Task
    eng = worker_project()
    for i in range(94):
        eng.state.tasks.append(Task(
            id=f"T{i + 100:03d}", goal="build the declared component " * 6,
            capability="coding", gate="G5", acceptance=["it lands"],
            tests=["tests/t.py"]))
    assert len(json.dumps(eng.status(), default=str)) < CAPS["status"]


def test_the_worker_still_receives_everything():
    """Nothing was cut. The bundle is unchanged; it changed *route*."""
    eng = worker_project()
    result = eng.build_task_input("T001")
    bundle = result["bundle"]
    on_disk = (eng.ws.root / handle(result)["system_path"]).read_text()
    assert on_disk == bundle["system_prompt"]
    assert len(bundle["system_prompt"]) > 10_000
    prompt = (eng.ws.root / handle(result)["prompt_path"]).read_text()
    assert prompt == bundle["prompt"]


# ---------------------------------------------------------------------------
# the dispatch is the engine's decision
# ---------------------------------------------------------------------------

def test_every_agent_call_parameter_comes_from_the_engine():
    eng = worker_project()
    call = eng.build_task_input("T001")["agent_call"]
    assert set(call) == {"subagent_type", "description",
                         "run_in_background", "prompt"}
    assert call["subagent_type"] == "general-purpose"
    assert "T001" in call["description"]
    assert call["prompt"].startswith("You are a fresh task worker")
    # the child is pointed at its contract, not handed a copy of it
    assert "TASK_INPUTS" in call["prompt"]


def test_the_capability_decides_the_profile_with_no_session_change():
    """A session file never chooses the profile: change the capability and the
    directive follows."""
    eng = worker_project()
    task = next(t for t in eng.state.tasks if t.id == "T001")
    task.capability = "review"
    eng.save()
    call = eng.build_task_input("T001")["agent_call"]
    assert call["subagent_type"] == "Explore"


def test_foreground_or_background_follows_the_environment():
    """Both modes delegate in the foreground by default.

    Headless: a yielded turn ends the attempt, so the call blocks -- a hard
    constraint the opt-in switch below cannot override.  Attended: the wait
    then equals the child's measured runtime (17-85 minutes per delegation
    across four runs) with zero extra turns, instead of a wait the manager
    must invent -- a recorded run slept 570 seconds and treated a wait
    timeout as an event.  ``COMPILER_WORKFLOW_BACKGROUND=1`` is the explicit
    way back into yielding for an attended run.
    """
    ATTENDED_DEFAULT = False        # foreground; the switch below opts in
    previous = os.environ.get("COMPILER_WORKFLOW_AUTOPILOT")
    previous_bg = os.environ.get("COMPILER_WORKFLOW_BACKGROUND")
    try:
        os.environ["COMPILER_WORKFLOW_AUTOPILOT"] = "1"
        os.environ["COMPILER_WORKFLOW_BACKGROUND"] = "1"
        assert dispatch.run_in_background() is False, \
            "headless must block even with the background switch set"
        os.environ.pop("COMPILER_WORKFLOW_AUTOPILOT")
        os.environ.pop("COMPILER_WORKFLOW_BACKGROUND")
        assert dispatch.run_in_background() is ATTENDED_DEFAULT
        os.environ["COMPILER_WORKFLOW_BACKGROUND"] = "1"
        assert dispatch.run_in_background() is True
    finally:
        for key, value in (("COMPILER_WORKFLOW_AUTOPILOT", previous),
                           ("COMPILER_WORKFLOW_BACKGROUND", previous_bg)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_the_child_is_told_to_file_its_own_report():
    eng = worker_project()
    prompt = eng.build_task_input("T001")["agent_call"]["prompt"]
    assert "task-report --file" in prompt
    assert "ONE line" in prompt
    # and the identity it must echo travels with the directive
    for field in ("invocation_id", "task_id", "context_sha256"):
        assert field in prompt, field


def test_the_output_contract_agrees_with_the_bootstrap():
    """Two instructions reach the child -- the bootstrap and the output
    contract in its system prompt.  They must not disagree about who files
    the report."""
    eng = worker_project()
    result = eng.build_task_input("T001")
    system = (eng.ws.root / handle(result)["system_path"]).read_text()
    assert "You file your own report" in system
    assert "task-report --file" in system
    assert "Return exactly\none JSON object" not in system


# ---------------------------------------------------------------------------
# the whole-run budget
# ---------------------------------------------------------------------------

def test_a_whole_run_of_delegations_fits_the_budget():
    eng = worker_project()
    per_task = size(eng.next()) + size(eng.build_task_input("T001"))
    review = size(review_project().build_review_bundle())
    total = per_task * DELEGATIONS_PER_RUN + review
    assert total < RUN_BUDGET_CHARS, (
        f"{total:,d} chars over {DELEGATIONS_PER_RUN} delegations exceeds the "
        f"{RUN_BUDGET_CHARS:,d}-character budget")
    # and it is not merely inside the bar -- it is an order of magnitude in
    assert total < RUN_BUDGET_CHARS // 5, f"{total:,d}"


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())


def test_a_coding_bundle_stays_small_and_records_its_knowledge():
    eng = worker_project()
    directive = eng.build_task_input("T001")
    system = (eng.ws.root / directive["system_path"]).read_text()
    assert len(system) < 30_000, len(system)
    sidecar = json.loads((eng.ws.root / directive["input_path"]).read_text())
    assert len(sidecar["knowledge_sha256"]) == 64


def test_the_budget_cuts_advice_before_declared_inputs():
    from compiler_agent.model import TaskInput
    from compiler_agent.task_worker import _enforce_budget
    ti = TaskInput(task={"id": "T1"}, procedure="p",
                   dependency_artifacts=["a100c/driver.py: " + "d" * 500,
                                         "COMPILE_CONTRACT.md: " + "c" * 500],
                   relevant_facts=[f"F{i:03d} " + "f" * 300 for i in range(20)],
                   defect_priors=[f"- AM{i} " + "p" * 300 for i in range(6)])
    _enforce_budget(ti, len(json.dumps(ti.to_dict())) - 3000)
    assert len(ti.dependency_artifacts) == 2
    assert any(o.startswith(("relevant_facts", "defect_priors")) for o in ti.omitted)
