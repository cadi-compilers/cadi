"""Parallel task attempts in git worktrees, landed by merge.

Why: the manager ran one task at a time because every worker wrote the same
tree (T009-T013 shared one dependency and still ran back to back, ~10 hours;
76 "file modified since read" edits on cui_90 came from writers sharing files).
A coding attempt now works in its own worktree on branch ``wf/<invocation>``
cut from the main tree's HEAD (or from its task's previous attempt branch, so
a retry continues the unfinished work).  When its report is filed the engine
commits the worktree with the same filtered staging as every engine commit and
merges the branch into the main tree:

- clean merge: the worktree and branch are removed;
- conflict: the merge is aborted, the branch is kept, and an ``integration``
  task is created to resolve it in the main tree; every task that depends on
  the original task also waits for that integration task;
- main tree busy (a main-tree writer is running, or the tree has program
  changes): the merge is queued and retried at the next dispatch or report.

Main-tree attempts remain for work whose evidence is bound to the main tree
(attack questions and grouped repairs scored by the private broker) and for
integration itself.  With concurrency 1, no repository, or version control
disabled, nothing here applies and the engine behaves as before.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from . import vcs

RUNTIME_DIR = ".workflow"
WORKTREE_DIR = ".workflow/wt"
BRANCH_PREFIX = "wf/"
DEFAULT_CONCURRENCY = 3
WORKTREE_CAPABILITIES = frozenset({"coding"})
#: Files that are git-ignored but which a worker needs in its tree.
CARRY_FILES = (".env",)


def concurrency(state) -> int:
    env = os.environ.get("COMPILER_WORKFLOW_CONCURRENCY", "").strip()
    try:
        value = int(env) if env else int(state.workload.get("concurrency", DEFAULT_CONCURRENCY))
    except (TypeError, ValueError):
        value = DEFAULT_CONCURRENCY
    return max(1, min(value, 8))


def available(engine) -> bool:
    return (concurrency(engine.state) > 1 and engine.vcs_enabled and vcs.available()
            and vcs.is_repo(engine.ws.root) and vcs.guard(engine.ws.root, engine.workflow_root))


def eligible(engine, task) -> bool:
    """Does this attempt run in its own worktree?"""
    if not available(engine) or task.capability not in WORKTREE_CAPABILITIES:
        return False
    from .attack_checks import group_for
    return not group_for(engine.state, task.id)


def queue(state) -> List[Dict[str, str]]:
    return state.workload.setdefault("merge_queue", [])


def pending_merge_tasks(state) -> List[str]:
    return [row["task_id"] for row in state.workload.get("merge_queue", [])]


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return vcs._git(root, list(args), check=check)  # noqa: SLF001 - shared git runner


def create(engine, task, invocation_id: str) -> Dict[str, str]:
    """Create the attempt's worktree; returns ``{"worktree", "branch", "base"}``."""
    root = engine.ws.root
    branch = BRANCH_PREFIX + invocation_id
    path = root / WORKTREE_DIR / invocation_id
    previous = engine.state.workload.get("attempt_branches", {}).get(task.id, "")
    base = previous if previous and _branch_exists(root, previous) else (vcs.head(root) or "HEAD")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
        _git(root, "worktree", "prune", check=False)
    _git(root, "worktree", "add", "-q", "-b", branch, str(path), base)
    for name in CARRY_FILES:
        source = root / name
        if source.is_file() and not (path / name).exists():
            shutil.copy2(source, path / name)
    return {"worktree": str(path), "branch": branch, "base": base}


def _branch_exists(root: Path, branch: str) -> bool:
    return _git(root, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode == 0


def main_tree_busy(engine, exclude_task: str = "", *, check_dirty: bool = True) -> str:
    """Why a merge into the main tree must wait, or ``""``."""
    from .task_worker import TaskLog
    for inv in TaskLog(engine.ws).invocations():
        if inv.finished_at or inv.task_id == exclude_task or getattr(inv, "worktree", ""):
            continue
        task = engine.state.task(inv.task_id)
        if task is not None and task.capability not in ("review", "debugging", "audit"):
            return f"main-tree attempt {inv.id} ({inv.task_id}) is running"
    if not check_dirty:
        return ""
    root = engine.ws.root
    status = _git(root, "status", "--porcelain", "--untracked-files=no", check=False).stdout
    program = [line[3:] for line in status.splitlines()
               if line[3:] and not line[3:].startswith(("docs/compiler-agent/", ".gitignore"))]
    if program:
        return f"main tree has uncommitted program changes ({', '.join(program[:3])})"
    return ""


def commit_attempt(task_id: str, invocation_id: str, worktree: str) -> Optional[str]:
    """Record the worker's changes on its branch (filtered staging)."""
    if not Path(worktree).is_dir():
        return None
    return vcs.commit(Path(worktree), f"[{task_id}] attempt {invocation_id}")


def remember_branch(state, task_id: str, branch: str) -> None:
    state.workload.setdefault("attempt_branches", {})[task_id] = branch


def enqueue(state, task_id: str, invocation_id: str, branch: str, worktree: str) -> None:
    rows = queue(state)
    if not any(r["branch"] == branch for r in rows):
        rows.append({"task_id": task_id, "invocation_id": invocation_id,
                     "branch": branch, "worktree": worktree})


def try_merge(engine, row: Dict[str, str]) -> Dict[str, object]:
    """Merge one queued branch; returns ``{"state": merged|deferred|conflict, ...}``."""
    root = engine.ws.root
    busy = main_tree_busy(engine, exclude_task=row["task_id"], check_dirty=False)
    if busy:
        return {"state": "deferred", "reason": busy}
    # The main tree's own bookkeeping goes in first so the merge sees a clean tree.
    vcs.commit(root, f"[{row['task_id']}] before merge {row['branch']}")
    busy = main_tree_busy(engine, exclude_task=row["task_id"])
    if busy:
        return {"state": "deferred", "reason": busy}
    proc = _git(root, "merge", "--no-ff", "--no-edit", "-m",
                f"[{row['task_id']}] merge {row['branch']}", row["branch"], check=False)
    if proc.returncode != 0:
        conflicts = _git(root, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split()
        _git(root, "merge", "--abort", check=False)
        return {"state": "conflict", "files": conflicts[:20],
                "detail": (proc.stdout + proc.stderr).strip()[-400:]}
    cleanup(root, row)
    return {"state": "merged", "head": vcs.head(root)}


def cleanup(root: Path, row: Dict[str, str]) -> None:
    worktree = row.get("worktree", "")
    if worktree:
        _git(root, "worktree", "remove", "--force", worktree, check=False)
        shutil.rmtree(worktree, ignore_errors=True)
    _git(root, "worktree", "prune", check=False)
    _git(root, "branch", "-D", row["branch"], check=False)


def process_queue(engine) -> List[Dict[str, object]]:
    """Land every queued branch that can land now; open integration work for conflicts."""
    results = []
    rows = queue(engine.state)
    for row in list(rows):
        if row.get("integration_task"):
            continue                      # an integrator owns it now
        outcome = try_merge(engine, row)
        results.append(dict(outcome, task_id=row["task_id"], branch=row["branch"]))
        if outcome["state"] == "merged":
            rows.remove(row)
            engine.state.log("worktree-merged", f"{row['task_id']} {row['branch']}")
            engine.state.workload.get("attempt_branches", {}).pop(row["task_id"], None)
        elif outcome["state"] == "conflict":
            row["integration_task"] = _open_integration(engine, row, outcome.get("files", []))
            engine.state.log("worktree-conflict",
                             f"{row['task_id']} {row['branch']} -> {row['integration_task']}")
    if results:
        engine.save()
    return results


def _open_integration(engine, row: Dict[str, str], files: List[str]) -> str:
    goal = (f"Merge branch {row['branch']} (task {row['task_id']}) into the main tree: "
            f"run `git merge --no-ff {row['branch']}`, resolve the conflicts "
            f"({', '.join(files[:8]) or 'see git status'}) keeping both sides' intent, "
            "and run the tests both sides touch.")
    task = engine.add_task(goal, capability="integration", origin="engine",
                           parent_task=row["task_id"],
                           acceptance=[f"branch {row['branch']} is merged into the main tree",
                                       "the tests the merged changes touch pass"],
                           tests=["the tests named by both merged tasks"],
                           tags=["merge"])
    for other in engine.state.tasks:
        if row["task_id"] in other.dependencies and task.id not in other.dependencies \
                and other.id != task.id:
            other.dependencies.append(task.id)
    return task.id


def finish_integration(engine, task_id: str) -> None:
    """An integration task completed: its branch is in the main tree now."""
    rows = queue(engine.state)
    for row in list(rows):
        if row.get("integration_task") == task_id:
            cleanup(engine.ws.root, row)
            rows.remove(row)
            engine.state.workload.get("attempt_branches", {}).pop(row["task_id"], None)


def cleanup_tree_only(root: Path, worktree: str) -> None:
    """Remove a parked attempt's directory; its branch stays for the retry."""
    if worktree:
        _git(Path(root), "worktree", "remove", "--force", worktree, check=False)
        shutil.rmtree(worktree, ignore_errors=True)
    _git(Path(root), "worktree", "prune", check=False)


def park(engine, inv) -> None:
    """An attempt that ended without a report: keep its work on its branch."""
    if not getattr(inv, "worktree", ""):
        return
    commit_attempt(inv.task_id, inv.id, inv.worktree)
    remember_branch(engine.state, inv.task_id, inv.branch)
    cleanup_tree_only(engine.ws.root, inv.worktree)


PARALLEL_PHASES = ("IMPLEMENTATION", "INTEGRATION", "DEBUGGING")


def _worktree_task(state, task) -> bool:
    from .attack_checks import group_for
    return task.capability in WORKTREE_CAPABILITIES and not group_for(state, task.id)


def parallel_candidates(state, ws, first_id: str = "") -> List[str]:
    """Ready coding tasks that can start now in their own worktrees.

    Bounded by the concurrency cap (running attempts count against it), only
    in implementation-type phases after the plan review passed, and never two
    tasks that share a declared output or conflict domain.
    """
    from .scheduler import conflicts, ready_tasks
    import copy
    cap = concurrency(state)
    if (cap <= 1 or state.phase not in PARALLEL_PHASES or state.gates.get("G3") != "PASS"
            or not vcs.available() or not vcs.is_repo(ws.root)):
        return []
    running = [t for t in state.tasks if t.status == "RUNNING"]
    slots = cap - len(running) - (1 if first_id else 0)
    if slots <= 0:
        return []
    view = copy.deepcopy(state)
    first = view.task(first_id) if first_id else None
    chosen = list(running) + ([first] if first else [])
    picks: List[str] = []
    for task in ready_tasks(view):
        if task.id == first_id or not _worktree_task(view, task):
            continue
        if any(conflicts(task, other) for other in chosen):
            continue
        picks.append(task.id)
        chosen.append(task)
        if len(picks) >= slots:
            break
    return picks
