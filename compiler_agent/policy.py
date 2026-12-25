"""Shared scheduling view for status, next-action and recovery.

Persistent legacy phase names remain readable. Activity is separate from the
project objective; diagnostic tags never create a new objective.
"""
import re
from pathlib import Path

from .scheduler import ready_tasks

ACCEPTANCE_SCOPES = ("correctness_only", "correctness_and_performance")


def correctness_only(state):
    if state.acceptance_scope not in ACCEPTANCE_SCOPES:
        raise ValueError(f"unknown acceptance scope: {state.acceptance_scope}")
    return state.acceptance_scope == "correctness_only"


def pin_scope(state, root):
    """Read the optional policy from the target input; persist it across resumes.

    Removing a declaration does not silently re-enable performance work.
    No extra input file or benchmark artifact is required.
    """
    from .evidence import resolve
    reference = str(state.inputs.get("chip", "chip.md"))
    if Path(reference).is_absolute():
        try:
            reference = str(Path(reference).resolve().relative_to(Path(root).resolve()))
        except ValueError:
            reference = ""
    path = resolve(root, reference) if reference else None
    text = path.read_text() if path and path.is_file() else ""
    values = re.findall(r"(?mi)^Acceptance scope:\s*([^\r\n]*)$", text)
    if len(values) > 1 or (values and values[0].strip() not in ACCEPTANCE_SCOPES):
        raise ValueError("Acceptance scope must occur once and name correctness_only or correctness_and_performance")
    if values:
        state.acceptance_scope = values[0].strip()
    correctness_only(state)  # Refuse corrupt state rather than inventing a scope.


def optimization_task(task):
    # These markers select measured performance work. Basic compiler passes use
    # ordinary coding/input tasks, so correctness_only does not filter them out.
    return (task.capability == "optimization" or task.purpose == "optimization"
            or task.gate == "G9" or "optimization" in task.tags)


def scope_context(state):
    if correctness_only(state):
        return ("## Acceptance scope: correctness_only\n"
                "Current acceptance is correctness only: no performance metrics, "
                "benchmark, timing output or optimization round is required. "
                "Complete after current full native execution and comparison, with "
                "fresh contract review and all required multi-worker and specialized "
                "instruction evidence. Preserve references and comparison policies. "
                "Retain basic compiler optimizations (CSE, DCE, constant folding/propagation, "
                "copy propagation, strength reduction and LICM) as ordinary coding/input "
                "implementation work with legality and result checks, not performance tasks. "
                "Do not schedule performance optimization or claim G9 passed.\n")
    return "## Acceptance scope: correctness_and_performance\nCurrent full correctness and measured improvement are required.\n"

PREPARATION = {"BOOTSTRAP", "ENVIRONMENT_ANALYSIS", "CHIP_ANALYSIS",
               "WORKLOAD_ANALYSIS", "PLANNING", "PLAN_REVIEW"}


def objective(state):
    phase = state.phase
    origin = state.return_phase if phase in ("DEBUGGING", "REPLANNING", "BLOCKED") else phase
    if phase == "DONE":
        return "done"
    if not correctness_only(state) and (origin in ("OPTIMIZATION", "FINAL_VALIDATION") or state.return_phase in ("OPTIMIZATION", "FINAL_VALIDATION")):
        return "optimization"
    if origin in PREPARATION:
        return "prepare"
    return "correctness"


def activity(state):
    return {"DEBUGGING": "debug", "REPLANNING": "revise-contract",
            "PLAN_REVIEW": "review", "BLOCKED": "external-blocker"}.get(state.phase, "work")


def candidates(state, correctness):
    if state.phase in ("BLOCKED", "DONE"):
        return []
    ready = [t for t in ready_tasks(state) if t.purpose != "advisory" and t.failure_kind != "implementation"]
    if correctness_only(state):
        ready = [t for t in ready if not optimization_task(t)]
    lane = objective(state)
    if state.phase in ("PLANNING", "PLAN_REVIEW", "REPLANNING") and state.gates.get("G3") != "PASS":
        ready = [t for t in ready if t.capability in ("planning", "analysis", "review", "validation")]
    elif lane == "optimization" and correctness != "PASS":
        ready = [t for t in ready if t.capability == "validation" or "input-repair" in t.tags]
    elif not correctness_only(state) and (correctness == "PASS" or lane == "optimization"):
        ready = [t for t in ready if t.capability in ("optimization", "validation")
                 or "optimization" in t.tags]
    return sorted(ready, key=lambda t: 0 if "input-regression" in t.tags else 1)
