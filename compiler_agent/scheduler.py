"""Task-DAG scheduler.

Tasks describe *work*.  Agents are runtime executors chosen by capability.  The
scheduler never bakes an agent into a task definition, so the same DAG can be
executed by different agents, in parallel, or retried on a different model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from .model import Task, ProjectState


@dataclass
class AgentSpec:
    """A runtime executor: a role contract plus its capabilities."""

    id: str
    capabilities: List[str] = field(default_factory=lambda: ["coding"])
    read_only: bool = False
    description: str = ""
    contract: str = ""       # path to agents/<id>.md

    def can(self, capability: str) -> bool:
        return capability in self.capabilities


def refresh_statuses(state: ProjectState) -> None:
    """Recompute PENDING/BLOCKED/READY for non-terminal tasks."""
    # A task whose worktree branch has not merged yet is not available to its
    # dependents: its code is not in the main tree.
    unlanded = {row.get("task_id") for row in state.workload.get("merge_queue", [])}
    done = {t.id for t in state.tasks if t.status == "DONE" and t.id not in unlanded}
    failed = {t.id for t in state.tasks if t.status == "FAILED"}
    for t in state.tasks:
        if t.status in ("DONE", "RUNNING", "NEEDS_VERIFICATION", "DEFERRED"):
            continue
        if (t.capability == "attack" and t.status == "FAILED"
                and t.last_error.startswith("[EXTERNAL_BLOCKER]")):
            continue  # Only an explicit restart may resume an external blocker.
        if any(d in failed for d in t.dependencies):
            t.status = "BLOCKED"
        elif all(d in done for d in t.dependencies):
            t.status = "READY"
        else:
            t.status = "BLOCKED"


def _urgency(task: Task) -> tuple:
    """A task's own (slice, gate) rank, before anything it unblocks is counted."""
    return (0 if "vertical-slice" in task.tags else 1, task.gate or "G9")


def effective_urgency(state: ProjectState) -> Dict[str, tuple]:
    """Each unfinished task's (slice, gate) rank, inherited from what it unblocks.

    A task is as urgent as the most urgent unfinished task downstream of it: a
    G5 launcher the G4 vertical slice depends on is G4 work, and is on the
    slice's path.  Without this, a dependency is ranked by its own label and the
    slice waits behind every task that happens to carry an earlier one.
    """
    dependents: Dict[str, List[Task]] = {}
    for t in state.tasks:
        if t.status == "DONE":
            continue
        for d in t.dependencies:
            dependents.setdefault(d, []).append(t)
    memo: Dict[str, tuple] = {}

    def rank(task: Task, visiting: frozenset) -> tuple:
        if task.id in memo:
            return memo[task.id]
        best = _urgency(task)
        for child in dependents.get(task.id, []):
            if child.id not in visiting:  # a cycle is G3's to reject, not ours
                best = min(best, rank(child, visiting | {task.id}))
        memo[task.id] = best
        return best

    return {t.id: rank(t, frozenset()) for t in state.tasks if t.status != "DONE"}


def ready_tasks(state: ProjectState) -> List[Task]:
    refresh_statuses(state)
    urgency = effective_urgency(state)
    # Within a gate a runnable depth lane goes first: coverage work due at the
    # same gate must not starve it (the original order's anti-starvation rule).
    return sorted([t for t in state.tasks if t.status == "READY"],
                  key=lambda t: (*urgency[t.id], 0 if "depth-lane" in t.tags else 1, t.id))


def conflicts(a: Task, b: Task) -> bool:
    if a.id == b.id:
        return False
    if set(a.conflicts) & set(b.conflicts):
        return True
    # Two tasks that declare the same output would write the same file.
    return bool(set(a.outputs) & set(b.outputs))


def select_agent(task: Task, agents: Sequence[AgentSpec]) -> Optional[AgentSpec]:
    """Choose a capable, writable agent for a task."""
    for agent in agents:
        if agent.can(task.capability) and (not agent.read_only or task.capability == "review"):
            return agent
    return None


def next_task(state: ProjectState) -> Optional[Task]:
    tasks = ready_tasks(state)
    return tasks[0] if tasks else None


def is_complete(state: ProjectState) -> bool:
    required = [t for t in state.tasks if t.purpose != "advisory"]
    return bool(required) and all(t.status == "DONE" for t in required)


def blocked_forever(state: ProjectState) -> Optional[str]:
    """Return a task id that can never run because a dependency failed."""
    refresh_statuses(state)
    for t in state.tasks:
        if t.status in ("DONE",):
            continue
        failed_deps = [
            d for d in t.dependencies
            if (state.task(d) and state.task(d).status == "FAILED")  # type: ignore[union-attr]
        ]
        if failed_deps:
            return t.id
    return None
