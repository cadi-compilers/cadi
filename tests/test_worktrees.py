"""Parallel attempts in git worktrees: dispatch, merge, conflict, retry, spawn matching."""
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from compiler_agent import worktrees  # noqa: E402
from compiler_agent.task_worker import parse_task_report  # noqa: E402
from tests.test_task_worker import git, report_for, worker_project  # noqa: E402


def parallel_project():
    eng = worker_project()
    for name in ("a", "b"):
        eng.add_task(f"lower construct {name}", capability="coding",
                     outputs=[f"compiler/{name}.py"], acceptance=[f"{name} lowers"],
                     tests=["tests/e2e.py"])
    eng.save()
    git(eng.ws.root, "init", "-q")
    git(eng.ws.root, "add", "-A")
    git(eng.ws.root, "commit", "-qm", "baseline")
    return eng


def dispatch(eng, task_id):
    directive = eng.build_task_input(task_id)
    return directive, directive["bundle"]


def file(eng, bundle, outcome="COMPLETED"):
    return eng.record_task_report(parse_task_report(report_for(bundle, outcome)))


def tracked(root):
    return set(git(root, "ls-files").split())


def test_guidance_offers_parallel_work_up_to_the_cap():
    eng = parallel_project()
    action = eng.next()
    assert action["action"] == "delegate"
    first = action["task"]["id"]
    assert len(action["parallel"]) == worktrees.DEFAULT_CONCURRENCY - 1
    assert first not in action["parallel"]
    assert "also dispatch" in action["next_action"]
    # one running: the rest is still offered, the cap counts the running attempt
    dispatch(eng, first)
    running = eng.next()
    assert running["action"] == "delegate" and running["task"]["id"] != first
    assert len([running["task"]["id"], *running.get("parallel", [])]) == 2


def test_parallel_attempts_work_in_their_own_trees_and_merge_back():
    eng = parallel_project()
    ids = [t.id for t in eng.state.tasks if t.goal.startswith("lower construct")]
    d1, b1 = dispatch(eng, ids[0])
    d2, b2 = dispatch(eng, ids[1])
    root = eng.ws.root
    wt1, wt2 = root / d1["worktree"], root / d2["worktree"]
    assert wt1.is_dir() and wt2.is_dir() and wt1 != wt2
    assert d1["worktree"] in d1["agent_call"]["prompt"]
    assert f"--root {root}" in d1["agent_call"]["prompt"]
    (wt1 / "compiler/a.py").write_text("def lower_a():\n    return 'a'\n")
    (wt2 / "compiler/b.py").write_text("def lower_b():\n    return 'b'\n")
    assert not (root / "compiler/a.py").exists()        # the main tree is untouched
    r1 = file(eng, b1)
    assert r1["outcome"] == "COMPLETED" and r1["worktree"]["state"] == "merged", r1
    r2 = file(eng, b2)
    assert r2["worktree"]["state"] == "merged", r2
    assert {"compiler/a.py", "compiler/b.py"} <= tracked(root)
    assert not wt1.exists() and not wt2.exists()
    assert not [b for b in git(root, "branch", "--list", "wf/*").split() if b != "*"]
    assert worktrees.queue(eng.state) == []


def test_a_conflict_opens_integration_work_and_holds_dependents():
    eng = parallel_project()
    ids = [t.id for t in eng.state.tasks if t.goal.startswith("lower construct")]
    dependent = eng.add_task("use b", capability="coding", dependencies=[ids[1]],
                             acceptance=["uses b"], tests=["tests/e2e.py"])
    eng.save()
    d1, b1 = dispatch(eng, ids[0])
    d2, b2 = dispatch(eng, ids[1])
    root = eng.ws.root
    for directive, text in ((d1, "first = 1\n"), (d2, "second = 2\n")):
        (root / directive["worktree"] / "compiler/ir.py").write_text(text)
    assert file(eng, b1)["worktree"]["state"] == "merged"
    second = file(eng, b2)["worktree"]
    assert second["state"] == "conflict" and "compiler/ir.py" in second["files"]
    row = worktrees.queue(eng.state)[0]
    integration = eng.state.task(row["integration_task"])
    assert integration.capability == "integration"
    assert integration.id in eng.state.task(dependent.id).dependencies
    eng.next()
    assert eng.state.task(dependent.id).status != "READY"
    assert eng.state.task(ids[1]).status == "DONE"


def test_a_failed_attempt_parks_its_branch_and_the_retry_continues_it():
    eng = parallel_project()
    task_id = next(t.id for t in eng.state.tasks if t.goal == "lower construct a")
    d1, b1 = dispatch(eng, task_id)
    (eng.ws.root / d1["worktree"] / "compiler/a.py").write_text("half = True\n")
    parked = file(eng, b1, outcome="FAILED")["worktree"]
    assert parked["state"] == "parked"
    assert not (eng.ws.root / d1["worktree"]).exists()
    d2, _ = dispatch(eng, task_id)
    assert (eng.ws.root / d2["worktree"] / "compiler/a.py").read_text() == "half = True\n"


def test_the_spawn_guard_matches_each_pending_directive():
    from tests.test_zcode_hooks import agent_payload, run_hook
    eng = parallel_project()
    ids = [t.id for t in eng.state.tasks if t.goal.startswith("lower construct")]
    d1, _ = dispatch(eng, ids[0])
    d2, _ = dispatch(eng, ids[1])
    second = run_hook("spawn_guard.py", agent_payload(eng.ws.root, **d2["agent_call"]))
    assert second["hookSpecificOutput"]["updatedInput"]["prompt"] == d2["agent_call"]["prompt"]
    first = run_hook("spawn_guard.py", agent_payload(
        eng.ws.root, subagent_type="general-purpose", description=d1["agent_call"]["description"],
        prompt="do it"))
    assert first["hookSpecificOutput"]["updatedInput"]["prompt"] == d1["agent_call"]["prompt"]
    third = run_hook("spawn_guard.py", agent_payload(eng.ws.root, subagent_type="x", prompt="p"))
    assert third["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_concurrency_one_keeps_the_single_tree():
    eng = parallel_project()
    eng.state.workload["concurrency"] = 1
    eng.save()
    action = eng.next()
    assert "parallel" not in action
    directive, _ = dispatch(eng, action["task"]["id"])
    assert "worktree" not in directive
