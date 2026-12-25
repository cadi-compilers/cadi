"""The brief a compacted manager is rebuilt from: next step, open loops, decisions."""
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from compiler_agent import brief, jobs  # noqa: E402
from compiler_agent.engine import Engine  # noqa: E402
from tests.test_task_worker import worker_project  # noqa: E402
from tests.test_zcode_hooks import run_hook  # noqa: E402


def cli(root, *args, manager=True):
    env = dict(os.environ, PYTHONPATH=str(REPO))
    env.pop("COMPILER_AGENT_ROLE", None)
    if manager:
        env["COMPILER_AGENT_MANAGER"] = "1"
    out = subprocess.run([sys.executable, "-m", "compiler_agent", "--root", str(root), "--json", *args],
                         cwd=root, env=env, capture_output=True, text=True, timeout=120)
    return json.loads(out.stdout)


def test_the_brief_names_every_open_loop_and_recent_decision():
    eng = worker_project()
    directive = eng.build_task_input("T001")
    job = jobs.start(eng.ws.root, [sys.executable, "-c", "import time; time.sleep(30)"], label="slow probe")
    cli(eng.ws.root, "decision", "--reason", "slice first, then core", "--intent", "dispatch T001")
    eng = Engine(eng.ws.root, vcs_enabled=False)
    view = brief.build(eng)
    loops = view["open_loops"]
    assert loops["attempts_running"][0]["invocation"] == directive["invocation_id"]
    assert any(j["id"] == job for j in loops["jobs_running"])
    assert any("decision: slice first, then core -> dispatch T001" in d for d in view["recent_decisions"])
    assert view["budgets"]["full_scans"] == {"prepared": 0, "budget": 2}
    text = brief.render(view)
    assert len(text) <= 4000
    assert f"In flight: {directive['invocation_id']} T001" in text
    assert "Job running" in text and "Decided:" in text
    jobs.cancel(eng.ws.root, job)


def test_the_compaction_hook_injects_the_brief():
    eng = worker_project()
    eng.build_task_input("T001")
    context = run_hook("status_context.py", {"cwd": str(eng.ws.root),
                                              "hook_event_name": "SessionStart"})["additionalContext"]
    assert "Current state (read-only brief" in context
    assert "In flight:" in context and "Next:" in context


def test_the_stop_guard_waits_for_background_jobs():
    eng = worker_project()
    job = jobs.start(eng.ws.root, [sys.executable, "-c", "import time; time.sleep(30)"], label="scan")
    out = run_hook("stop_guard.py", {"hook_event_name": "Stop", "cwd": str(eng.ws.root),
                                     "stop_hook_active": False}, COMPILER_WORKFLOW_AUTOPILOT="1")
    assert out["decision"] == "block" and job in out["reason"]
    jobs.cancel(eng.ws.root, job)


def test_a_third_full_scan_is_a_judgment_point(tmp_path):
    from tests.test_input_regression import manifest, project
    eng = project(tmp_path)
    for _ in range(3):
        eng.prepare_regression(manifest())
    points = eng.status()["judgment"]["open"]
    assert any(p["kind"] == "full-scan-budget" for p in points)


def test_mcp_status_returns_the_brief():
    from tests.test_zcode_mcp import Server, tool_payload
    eng = worker_project()
    server = Server(eng.ws.root)
    try:
        board = tool_payload(server.call("workflow_status"))
        assert board["phase"] == "IMPLEMENTATION" and "budgets" in board and "text" not in board
        full = tool_payload(server.call("workflow_status", {"full": True}))
        assert "next_action" in full
    finally:
        server.close()
