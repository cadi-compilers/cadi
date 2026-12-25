"""Mechanical plan integrity: the structure a reviewer cannot be trusted to see.

Three defects used to pass every check in this workflow and every round of LLM
plan review:

* a **dangling dependency** -- a task depending on an id no task has.  The
  scheduler marks such a task BLOCKED and never reconsiders it, so the symptom
  is not an error message but a task that silently never runs.
* a **dependency cycle**.  :func:`scheduler.refresh_statuses` computes
  READY as "every dependency is DONE"; inside a cycle no member can ever be
  DONE, so every member stays BLOCKED forever.  A cycle is a *silent
  deadlock*, and nothing in the engine looked for one.
* a **real consumption edge that was never ordered** -- task B is written
  against an interface task A publishes, but B does not depend on A.  The two
  are then schedulable together and B is implemented against an interface that
  does not exist yet.

The first two are checkable from ``dependencies`` alone, so they are always
checked.  The third needs to know *who owns what*: ``inputs``/``outputs`` are
artifacts and ``dependencies`` is an ordering, and neither says which task owns
a capability.  That is what ``Task.provides`` / ``Task.consumes`` declare, and
every consumption check here is **inert for a plan that declares neither** --
an existing project keeps closing exactly as before.

This module is pure: it reads a :class:`ProjectState` and returns findings.  It
never mutates state, touches the filesystem, or runs a command, so gate G3 can
call it on every save.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Sequence, Set, Tuple

from .model import ProjectState, Task

#: Statuses whose task is finished: a hazard that needs ordering *before* the
#: work happens cannot be repaired retroactively, so a completed consumer is
#: not reported.  An unfinished one is live and is.
_FINISHED = ("DONE",)


def _ids(tasks: Sequence[Task]) -> List[str]:
    return [t.id for t in tasks]


def _strings(values: Iterable[object]) -> List[str]:
    return [str(v).strip() for v in (values or []) if str(v).strip()]


def _strongly_connected(edges: Dict[str, Set[str]]) -> List[List[str]]:
    """Tarjan's SCC, iteratively (no recursion bound on plan size).

    ``edges[a]`` holds the nodes ``a`` points at.  Returns only the components
    that are an actual cycle: more than one node, or a node pointing at
    itself.
    """
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    on_stack: Set[str] = set()
    stack: List[str] = []
    counter = 0
    found: List[List[str]] = []

    for root in edges:
        if root in index:
            continue
        work: List[Tuple[str, List[str]]] = [(root, sorted(edges.get(root, ())))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, pending = work[-1]
            if pending:
                nxt = pending.pop()
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, sorted(edges.get(nxt, ()))))
                elif nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component: List[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1 or node in edges.get(node, ()):
                    found.append(sorted(component))
    return found


def _reachable(edges: Dict[str, Set[str]], start: str) -> Set[str]:
    """Everything ``start`` reaches, following ``edges``."""
    seen: Set[str] = set()
    frontier = [start]
    while frontier:
        node = frontier.pop()
        for nxt in edges.get(node, ()):
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)
    return seen


def dependency_edges(tasks: Sequence[Task]) -> Dict[str, Set[str]]:
    """``task -> the tasks it must come after`` (its declared dependencies).

    Only edges whose endpoints are both real tasks: a dangling dependency is
    reported separately and must not be mistaken for an ordering.
    """
    known = set(_ids(tasks))
    return {t.id: {d for d in _strings(t.dependencies) if d in known and d != t.id}
            for t in tasks}


def check(state: ProjectState) -> Dict[str, List[str]]:
    """Return ``{"errors": [...], "advisories": [...]}`` for the plan's shape.

    ``errors`` are structural impossibilities: the plan cannot be executed as
    written.  ``advisories`` are surfaced but never block.
    """
    tasks = list(state.tasks or [])
    errors: List[str] = []
    advisories: List[str] = []
    if not tasks:
        return {"errors": errors, "advisories": advisories}

    # -- duplicate ids ----------------------------------------------------
    seen: Set[str] = set()
    duplicated: List[str] = []
    for task in tasks:
        if task.id in seen and task.id not in duplicated:
            duplicated.append(task.id)
        seen.add(task.id)
    for task_id in duplicated:
        errors.append(
            f"task id {task_id} is declared more than once; a dependency on it "
            "names two different pieces of work")

    known = set(seen)
    live = [t for t in tasks if t.status not in _FINISHED]

    # -- dangling and self dependencies -----------------------------------
    for task in live:
        declared = _strings(task.dependencies)
        for dep in declared:
            if dep == task.id:
                errors.append(
                    f"{task.id} depends on itself; it can never become READY "
                    "(remove the self-dependency)")
            elif dep not in known:
                errors.append(
                    f"{task.id} depends on {dep}, which no task declares; the "
                    "scheduler will hold it BLOCKED forever (declare the task "
                    "or drop the dependency)")

    # -- dependency cycles -------------------------------------------------
    edges = dependency_edges(tasks)
    unfinished = {t.id for t in live}
    for component in _strongly_connected(edges):
        if not (set(component) & unfinished):
            continue                     # already executed; not a live deadlock
        errors.append(
            "dependency cycle " + " -> ".join(component + [component[0]]) +
            "; no member can ever be READY because readiness requires every "
            "dependency to be DONE first (break the cycle by splitting the "
            "task that needs both directions)")

    # -- declared capability ownership (inert when nothing is declared) ----
    producers: Dict[str, List[str]] = {}
    for task in tasks:
        for name in _strings(task.provides):
            producers.setdefault(name, []).append(task.id)
    consumers: List[Tuple[Task, str]] = [
        (task, name) for task in tasks for name in _strings(task.consumes)]

    if not producers and not consumers:
        for task in tasks:
            if _strings(task.interfaces):
                advisories.append(
                    "no task declares provides/consumes; the interface "
                    "ownership and the ordering it implies cannot be checked "
                    "mechanically (declare --provides on the owner and "
                    "--consumes on each user)")
                break
        return {"errors": errors, "advisories": advisories}

    for name, owners in sorted(producers.items()):
        if len(owners) > 1:
            errors.append(
                f"interface {name!r} is provided by {', '.join(sorted(owners))}; "
                "a consumer cannot be ordered after an ambiguous owner (give "
                "each increment its own interface name, or make one task the "
                "owner and let the others depend on it)")

    overlay = {node: set(targets) for node, targets in edges.items()}
    for task, name in consumers:
        owners = producers.get(name) or []
        if not owners:
            if task.status in _FINISHED:
                continue
            errors.append(
                f"{task.id} consumes {name!r}, which no task provides; it is "
                "written against an interface the plan never produces (add the "
                "producing task, or correct the name)")
            continue
        if len(owners) > 1:
            continue                     # already reported as ambiguous
        owner = owners[0]
        if owner == task.id:
            continue                     # a task may use what it publishes
        overlay.setdefault(task.id, set()).add(owner)
        if task.status in _FINISHED:
            continue
        if owner not in _reachable(edges, task.id):
            errors.append(
                f"{task.id} consumes {name!r} from {owner} but is not ordered "
                f"after it (no dependency path {task.id} -> {owner}); the two "
                "are schedulable together, so the consumer would be written "
                f"against an interface that does not exist yet (add {owner} to "
                f"{task.id}'s dependencies)")

    # -- the consumption edges, once added, must still be a DAG ------------
    explicit = {" -> ".join(c) for c in _strongly_connected(edges)}
    for component in _strongly_connected(overlay):
        key = " -> ".join(component)
        if key in explicit:
            continue                     # already reported as a plain cycle
        if not (set(component) & unfinished):
            continue
        errors.append(
            "the declared consumption makes " + " -> ".join(component + [component[0]]) +
            " mutually dependent; this cannot be fixed by adding an ordering "
            "edge -- the capability split is wrong (extract the shared part "
            "into its own task both can depend on)")

    return {"errors": errors, "advisories": advisories}
