"""Single-operator optimization campaigns (``/workflow-optimize``).

Real git repositories and worktrees; the QEMU measurement job is replaced by a
stub that writes the result file a real job would, so the campaign's own
logic — baseline gating, computed accept/reject, guard regressions, protected
paths, lint judgments, budget, reset/refs, final-regression attribution, hook
routing and the MCP refusal — is exercised without a target toolchain.

Run without pytest:  python -m tests.test_opt_campaign
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import opt_campaign as oc  # noqa: E402
from compiler_agent import opt_measure as om  # noqa: E402

TARGET = "suite/perf/softmax_log.py"
OPS = [
    {"name": "softmax_log", "path": TARGET, "lane": "perf", "family": "reduce",
     "kernels": ["_softmax_log_kernel"], "cases": 6,
     "tags": ["reduce.max", "math.exp", "mem.load", "mem.store"]},
    {"name": "logsumexp", "path": "suite/perf/logsumexp.py", "lane": "perf", "family": "reduce",
     "kernels": ["_lse"], "cases": 6, "tags": ["reduce.max", "math.exp", "mem.load"]},
    {"name": "mean", "path": "suite/dev/mean.py", "lane": "dev", "family": "reduce",
     "kernels": ["_mean"], "cases": 4, "tags": ["reduce.sum", "mem.load"]},
    {"name": "gather", "path": "suite/dev/gather.py", "lane": "dev", "family": "memory",
     "kernels": ["_gather"], "cases": 4, "tags": ["mem.gather"]},
]


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def make_project(tmp: Path) -> Path:
    root = tmp / "proj"
    (root / "ops" / "suite").mkdir(parents=True)
    (root / "ops" / "suite" / "manifest.json").write_text(json.dumps({"operators": OPS}))
    (root / "compiler").mkdir()
    (root / "compiler" / "passes.py").write_text("PASSES = ['cse']\n")
    (root / ".gitignore").write_text("/.workflow/\n/.env\n")
    (root / ".env").write_text(f"COMPILER_PROJECT_ROOT={root}\nPYTHONPATH={root}:{root}/ops/harness\n"
                               f"OTHER={root}-sibling\n")
    git(tmp, "init", "-q", str(root))
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


class FakeMeasure:
    """Stands in for ``_start_measure``: the next result per kind is queued by the test."""

    def __init__(self):
        self.queue = []
        self.count = 0

    def push(self, target_metric, *, passed=True, guards=None):
        self.queue.append((target_metric, passed, guards or {}))

    def __call__(self, campaign, label, *, kind, with_guard=True):
        metric, passed, guards = self.queue.pop(0)
        out = oc.campaign_dir(Path(campaign["project"]), campaign["slug"]) / "measure" / label
        out.mkdir(parents=True, exist_ok=True)
        operators = [{"path": campaign["operator"], "role": "target", "passed": passed,
                      "metric": metric if passed else None, "failure_count": 0 if passed else 2,
                      "failures": [] if passed else [{"id": "c1", "error": "mismatch"}]}]
        for path in campaign["guard"]:
            g_passed, g_metric = guards.get(path, (True, 1000))
            operators.append({"path": path, "role": "guard", "passed": g_passed,
                              "metric": g_metric if g_passed else None})
        result = {"commit": git(campaign["worktree"], "rev-parse", "HEAD"), "operators": operators}
        (out / "result.json").write_text(json.dumps(result))
        self.count += 1
        job = f"FAKE-{self.count}"
        campaign["jobs"].append({"id": job, "kind": kind, "label": label, "out": str(out),
                                 "state": "running"})
        return job


#: Fake job ids still "running"; every other fake job has finished.
RUNNING = set()


def install_fakes(fake):
    saved = (oc._start_measure, oc.jobs.status)
    oc._start_measure = fake
    oc.jobs.status = lambda root, job, tail=0: (
        {"state": "running"} if job in RUNNING else {"state": "done", "exit": 0})
    return saved


def restore(saved):
    oc._start_measure, oc.jobs.status = saved


def commit_change(tree, path, text, message="candidate"):
    target = Path(tree) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", message)
    return git(tree, "rev-parse", "HEAD")


def with_campaign(test):
    def run():
        with tempfile.TemporaryDirectory() as tmp:
            project = make_project(Path(tmp))
            fake = FakeMeasure()
            saved = install_fakes(fake)
            try:
                test(project, fake)
            finally:
                restore(saved)
    run.__name__ = test.__name__
    return run


def started(project, fake, baseline=1000, **kw):
    fake.push(baseline)
    oc.start(project, "softmax_log", **kw)
    return oc.status(project)


def raises(fn, *args, contains="", **kw):
    try:
        fn(*args, **kw)
    except oc.CampaignError as exc:
        assert contains in str(exc), str(exc)
        return str(exc)
    raise AssertionError("expected CampaignError")


# ------------------------------------------------------------------ tests


def test_guard_set_ranks_tag_and_family_neighbours():
    manifest = {"operators": OPS}
    assert oc.guard_set(manifest, OPS[0], 2) == ["suite/perf/logsumexp.py", "suite/dev/mean.py"]
    assert "suite/dev/gather.py" not in oc.guard_set(manifest, OPS[0], 8)


def test_operator_resolution_by_name_stem_or_path():
    manifest = {"operators": OPS}
    assert oc.resolve_operator(manifest, "softmax_log")["path"] == TARGET
    assert oc.resolve_operator(manifest, TARGET)["name"] == "softmax_log"
    try:
        oc.resolve_operator(manifest, "softmax")
    except oc.CampaignError as exc:
        assert "softmax_log" in str(exc)
    else:
        raise AssertionError("an unknown operator must be refused")


@with_campaign
def test_start_creates_worktree_env_pointer_and_ready_baseline(project, fake):
    view = started(project, fake)
    tree = Path(view["worktree"])
    assert tree == project.resolve().parent / "proj-opt-softmax_log"
    assert git(tree, "rev-parse", "--abbrev-ref", "HEAD") == "opt/softmax_log"
    env = (tree / ".env").read_text()
    assert f"COMPILER_PROJECT_ROOT={tree}\n" in env and f"{tree}/ops/harness" in env
    assert f"OTHER={project}-sibling" in env or f"OTHER={project.resolve()}-sibling" in env  # only whole path components are rewritten
    assert json.loads((tree / ".workflow" / "OPT_CAMPAIGN.json").read_text())["slug"] == "softmax_log"
    assert view["status"] == "ready" and view["baseline_metric"] == 1000
    assert "opt-check" in view["next_action"]
    # Resuming returns the same campaign rather than a second worktree.
    assert oc.start(project, "softmax_log")["resumed"] is True
    # The main tree is untouched and no workflow state was created.
    assert git(project, "status", "--porcelain") == ""
    assert not (project / "docs" / "compiler-agent" / "PROJECT_STATE.json").exists()


@with_campaign
def test_an_incorrect_operator_blocks_the_campaign(project, fake):
    fake.push(None, passed=False)
    view = oc.start(project, "softmax_log")
    assert view["status"] == "blocked-correctness"
    assert "workflow run" in view["next_action"]
    raises(oc.check, project, contains="blocked-correctness")


@with_campaign
def test_improving_candidate_is_accepted_and_becomes_the_best(project, fake):
    tree = started(project, fake)["worktree"]
    raises(oc.check, project, contains="no new commit")
    (Path(tree) / "compiler" / "passes.py").write_text("PASSES = ['cse', 'licm']\n")
    raises(oc.check, project, contains="uncommitted")
    git(tree, "commit", "-qam", "add licm")
    head = git(tree, "rev-parse", "HEAD")
    fake.push(900)
    oc.check(project)
    view = oc.status(project)
    assert view["last_candidate"]["decision"]["verdict"] == "accept-ready"
    assert view["last_candidate"]["decision"]["improvement_pct"] == 10.0
    view = oc.accept(project)
    assert view["best_metric"] == 900 and view["best_commit"] == head[:12]
    assert git(tree, "rev-parse", f"refs/opt/softmax_log/accepted-1") == head


@with_campaign
def test_small_gain_is_rejected_and_the_worktree_resets(project, fake):
    tree = started(project, fake)["worktree"]
    base = git(tree, "rev-parse", "HEAD")
    head = commit_change(tree, "compiler/passes.py", "PASSES = ['cse', 'dce']\n")
    fake.push(990)
    oc.check(project)
    decision = oc.status(project)["last_candidate"]["decision"]
    assert decision["verdict"] == "reject" and "below the 2.0% threshold" in decision["reasons"][0]
    raises(oc.accept, project, contains="rejected")
    oc.reject(project)
    assert git(tree, "rev-parse", "HEAD") == base
    assert git(tree, "rev-parse", "refs/opt/softmax_log/rejected-1") == head


@with_campaign
def test_guard_regression_and_protected_paths_reject(project, fake):
    tree = started(project, fake)["worktree"]
    commit_change(tree, "compiler/passes.py", "PASSES = ['fast']\n")
    fake.push(500, guards={"suite/perf/logsumexp.py": (True, 1100)})
    oc.check(project)
    reasons = oc.status(project)["last_candidate"]["decision"]["reasons"]
    assert any("logsumexp.py +10.0%" in r for r in reasons)
    oc.reject(project)
    commit_change(tree, "ops/suite/perf/softmax_log.py", "# looser tolerance\n")
    fake.push(500)
    oc.check(project)
    reasons = oc.status(project)["last_candidate"]["decision"]["reasons"]
    assert any("protected paths" in r for r in reasons)


@with_campaign
def test_a_guard_failing_at_the_base_is_tolerated_but_a_new_failure_is_not(project, fake):
    fake.push(1000, guards={"suite/dev/mean.py": (False, None)})
    tree = oc.start(project, "softmax_log")["worktree"]
    commit_change(tree, "compiler/passes.py", "PASSES = ['a']\n")
    fake.push(800, guards={"suite/dev/mean.py": (False, None)})
    oc.check(project)
    assert oc.status(project)["last_candidate"]["decision"]["verdict"] == "accept-ready"
    oc.accept(project)
    commit_change(tree, "compiler/passes.py", "PASSES = ['b']\n")
    fake.push(700, guards={"suite/perf/logsumexp.py": (False, None)})
    oc.check(project)
    reasons = oc.status(project)["last_candidate"]["decision"]["reasons"]
    assert any("logsumexp.py became incorrect" in r for r in reasons)


@with_campaign
def test_operator_names_in_compiler_code_need_a_reason(project, fake):
    tree = started(project, fake, bench_shapes=[[1, 8, 256, 64]])["worktree"]
    commit_change(tree, "tests/test_softmax_log.py", "def test_softmax_log(): pass\n")
    commit_change(tree, "compiler/passes.py",
                  "if kernel.name == 'softmax_log':\n    TILE = (1, 8, 256, 64)\n")
    fake.push(600)
    oc.check(project)
    last = oc.status(project)["last_candidate"]
    assert last["decision"]["verdict"] == "judgment"
    assert len(last["lint"]) == 2 and all("compiler/passes.py" in f for f in last["lint"])
    raises(oc.accept, project, contains="--reason")
    view = oc.accept(project, reason="structural reduction-tree guard")
    assert view["best_metric"] == 600


@with_campaign
def test_the_candidate_budget_is_enforced(project, fake):
    tree = started(project, fake, rounds=1)["worktree"]
    commit_change(tree, "compiler/passes.py", "PASSES = ['x']\n")
    fake.push(999)
    oc.check(project)
    oc.reject(project)
    commit_change(tree, "compiler/passes.py", "PASSES = ['y']\n")
    raises(oc.check, project, contains="budget")
    assert "opt-finish" in oc.status(project)["next_action"]


@with_campaign
def test_final_regression_counts_only_new_failures(project, fake):
    tree = started(project, fake)["worktree"]
    commit_change(tree, "compiler/passes.py", "PASSES = ['fast']\n")
    fake.push(500)
    oc.check(project)
    oc.accept(project)
    started_jobs = []
    saved_start = oc.jobs.start
    oc.jobs.start = lambda *a, **k: started_jobs.append(a) or "FAKE-FINAL"
    RUNNING.add("FAKE-FINAL")
    try:
        view = oc.finish(project)
    finally:
        oc.jobs.start = saved_start
    assert view["status"] == "final-regression" and started_jobs
    record = Path(tree) / "docs/compiler-agent/optimizations/softmax_log/RECORD.md"
    assert "Baseline: 1,000" in record.read_text() and git(tree, "status", "--porcelain") == ""
    index = (Path(tree) / "docs/compiler-agent/optimizations/INDEX.md").read_text()
    assert "(softmax_log/RECORD.md)" in index and "50.0% fewer critical_insns" in index

    def fake_run(tree_path, corpus, path, out, env):
        at_base = "base-tree" in str(tree_path)
        failing = {"suite/dev/mean.py": ["m1"],                  # fails at head and base
                   "suite/dev/gather.py": [] if at_base else ["g1"]}.get(path, [])
        cases = [{"id": i, "passed": False} for i in failing] + [{"id": "ok", "passed": True}]
        return {"total": len(cases), "passed": 1, "cases": cases}
    saved_run = oc._run_operator
    oc._run_operator = fake_run
    try:
        oc.regress(oc.campaign_path(project, "softmax_log"), "full")
    finally:
        oc._run_operator = saved_run
    final = json.loads((oc.campaign_dir(project, "softmax_log") / "final" / "final.json").read_text())
    assert final["new_failures"] == {"suite/dev/gather.py": ["g1"]}
    assert list(final["preexisting_failures"]) == ["suite/dev/mean.py"]
    RUNNING.discard("FAKE-FINAL")
    view = oc.status(project)
    assert view["status"] == "regressions" and "repair candidate" in view["next_action"]


def test_counts_parse_and_aggregate_take_the_best_thread_per_case():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "c.txt"
        path.write_text("# insn_count v1\nvcpu 0 5000 0 0\nvcpu 1 700 300 10\nvcpu 2 650 280 10\n"
                        "tb 0x10000 10 7 3 0 -\n")
        parsed = om.parse_counts(path)
        summary = om.summarize(parsed)
        assert summary["critical"] == 700 and summary["main_thread"] == 5000
        assert summary["critical_ime"] == 10 and parsed["blocks"][0]["execs"] == 10
        single = Path(tmp) / "s.txt"
        single.write_text("vcpu 0 900 40 0\n")
        assert om.summarize(om.parse_counts(single))["critical"] == 900
    cases = [{"id": "a", "kind": "case", "runs": [
                 {"threads": 1, "passed": True, "critical": 1000, "critical_vector": 1, "critical_ime": 0},
                 {"threads": 4, "passed": True, "critical": 300, "critical_vector": 1, "critical_ime": 0}]},
             {"id": "b", "kind": "bench", "runs": [
                 {"threads": 1, "passed": True, "critical": 50, "critical_vector": 1, "critical_ime": 0},
                 {"threads": 4, "passed": True, "critical": 80, "critical_vector": 1, "critical_ime": 0}]}]
    every = om.aggregate(cases, bench_only=False)
    assert every["metric"] == 350 and every["best_threads"] == {"a": 4, "b": 1}
    assert om.aggregate(cases, bench_only=True)["metric"] == 50
    cases[0]["runs"][1].update(passed=False, error="mismatch")
    broken = om.aggregate(cases, bench_only=False)
    assert broken["metric"] is None and broken["failure_count"] == 1


def test_symbolize_maps_addresses_to_the_enclosing_symbol():
    table = [(0x1000, "main"), (0x1200, "kernel_body")]
    assert om.symbolize(0x1210, table) == "kernel_body+0x10"
    assert om.symbolize(0x10, table) == "?"
    assert om.symbolize(0x7F0000001000, table, (0x1000, 0x2000)) == om.OUTSIDE
    assert om.symbolize(0x1010, table, (0x1000, 0x2000)) == "main+0x10"


def test_env_files_parse_without_shell_expansion():
    with tempfile.TemporaryDirectory() as tmp:
        env = Path(tmp) / ".env"
        env.write_text("# c\nA=1\nexport B='two words'\nC=$HOME/x\n\n")
        assert om.load_env_file(env) == {"A": "1", "B": "two words", "C": "$HOME/x"}


def _hook(script, root, payload, extra_env=None):
    env = {k: v for k, v in os.environ.items() if k != "COMPILER_WORKFLOW_SESSION"}
    env.update(extra_env or {})
    proc = subprocess.run([sys.executable, str(REPO / "zcode" / script)], input=json.dumps(
        {"cwd": str(root), **payload}), capture_output=True, text=True, env=env, timeout=60)
    return proc.stdout


def test_hooks_route_an_optimize_session_to_the_campaign_brief():
    with tempfile.TemporaryDirectory() as tmp:
        project = make_project(Path(tmp))
        fake = FakeMeasure()
        saved = install_fakes(fake)
        try:
            fake.push(1000)
            oc.start(project, "softmax_log")
            oc.status(project)
        finally:
            restore(saved)
        # Marked by the /workflow-optimize prompt, then recognised by session id.
        out = json.loads(_hook("status_context.py", project,
                               {"session_id": "s-1", "prompt": "/workflow-optimize softmax_log"}))
        assert "Operator optimization session" in out["additionalContext"]
        assert "softmax_log.py: ready" in out["additionalContext"]
        later = json.loads(_hook("status_context.py", project, {"session_id": "s-1", "prompt": "go on"}))
        assert "Operator optimization session" in later["additionalContext"]
        # Another session in the same project is not an optimization session.
        other = json.loads(_hook("status_context.py", project, {"session_id": "s-2", "prompt": "status"}))
        assert "Operator optimization session" not in other["additionalContext"]
        # The worktree is recognised by its pointer; the environment flag works anywhere.
        tree = project.parent / "proj-opt-softmax_log"
        assert "Operator optimization" in _hook("status_context.py", tree, {"prompt": "x"})
        assert "Operator optimization" in _hook("status_context.py", project, {"prompt": "x"},
                                                {"COMPILER_WORKFLOW_SESSION": "optimize"})
        # The stop guard never holds an optimization session.
        assert _hook("stop_guard.py", tree, {}, {"WORKFLOW_STOP_GUARD": "on"}).strip() == ""


def test_the_mcp_server_refuses_manager_tools_in_an_optimize_session():
    sys.path.insert(0, str(REPO / "zcode"))
    import mcp_workflow_server as server
    os.environ["COMPILER_WORKFLOW_SESSION"] = "optimize"
    try:
        text, is_error = server.call_tool("workflow_status", {})
    finally:
        del os.environ["COMPILER_WORKFLOW_SESSION"]
    assert is_error and "workflow-optimize" in text


def test_normalize_operator_report_supports_compiler_api_list_format():
    rows = [
        {"operator": "suite/dev/add.py", "shape": [16], "dtype": "float32", "status": "PASS", "detail": ""},
        {"operator": "suite/dev/add.py", "shape": [32], "dtype": "float16", "status": "MISMATCH", "detail": "bad"},
    ]
    norm = oc._normalize_operator_report(rows)
    assert norm["total"] == 2 and norm["passed"] == 1
    assert [c["passed"] for c in norm["cases"]] == [True, False]
    dict_rep = {"total": 1, "passed": 1, "cases": [{"id": "c0", "passed": True}]}
    assert oc._normalize_operator_report(dict_rep) is dict_rep


def test_opt_commands_run_without_workflow_state_or_its_lock():
    from compiler_agent.cli import MANAGER_COMMANDS, main
    with tempfile.TemporaryDirectory() as tmp:
        project = make_project(Path(tmp))
        assert main(["--root", str(project), "opt-status"]) == 1  # no campaign: an error, not a crash
        assert not (project / "docs" / "compiler-agent").exists()
    assert not any(c.startswith("opt-") for c in MANAGER_COMMANDS)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for test in tests:
        test()
        print("ok", test.__name__)
