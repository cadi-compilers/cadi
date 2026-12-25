"""JSON-RPC regression for the lightweight zcode MCP server.

Drives the real stdio server process the way zcode does — initialize,
tools/list, tools/call — through the six manager tools: the delegation round
trip (dispatch -> the worker files its report through the CLI -> status),
lenient arguments, the 20-second call budget with background jobs, bounded
replies, and the worker/manager command boundary.

Run without pytest:  python -m tests.test_zcode_mcp
Run with pytest:     pytest tests/test_zcode_mcp.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from tests.test_task_worker import worker_project  # noqa: E402

SERVER = REPO / "zcode" / "mcp_workflow_server.py"


class Server:
    """A real MCP server process: one JSON-RPC line in, one line out."""

    def __init__(self, root: Path, **extra_env: str):
        env = dict(os.environ)
        env["COMPILER_PROJECT_ROOT"] = str(root)
        env["COMPILER_WORKFLOW_HOME"] = str(REPO)
        env.pop("COMPILER_AGENT_MANAGER", None)
        env.update(extra_env)
        self.proc = subprocess.Popen(
            [sys.executable, str(SERVER)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, env=env)
        self._id = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            payload["params"] = params
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, "the server closed the connection before answering"
        return json.loads(line)

    def call(self, name: str, arguments: dict | None = None) -> dict:
        return self.request("tools/call", {"name": name,
                                           "arguments": arguments or {}})

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            self.proc.kill()


def tool_text(response: dict) -> str:
    result = response.get("result") or {}
    content = result.get("content") or [{}]
    return str(content[0].get("text", ""))


def tool_payload(response: dict):
    text = tool_text(response)
    try:
        return json.loads(text)
    except ValueError:
        return text


def read_sidecar(root: Path, dispatch: dict) -> dict:
    """The worker's contract, read from disk the way the child reads it.

    The dispatch directive carries two paths, not the bundle: the payload
    never passes through the manager's context.  A test that reconstructed
    the report from an inline bundle would be exercising a flow that no
    longer exists.
    """
    return json.loads((root / dispatch["input_path"]).read_text())


def report_for(source: dict, outcome: str = "COMPLETED") -> str:
    """A worker report bound to the contract, as the child would produce it."""
    contract = source["task"]
    payload = {
        "invocation_id": source["invocation_id"],
        "task_id": source["task_id"],
        "attempt": source["attempt"],
        "context_sha256": source["context_sha256"],
        "outcome": outcome,
        # large on purpose: the report travels through a temp file, never
        # argv (the E2BIG lesson from the debug/audit handoff)
        "summary": "the worker executed the task. " + "detail " * 30000,
        "commands": [{"command": "true", "exit_code": 0, "observed": "ok"}],
        "acceptance": [{"ref": f"acceptance[{i}]", "command": "true",
                        "exit_code": 0, "observed": "ok"}
                       for i in range(len(contract.get("acceptance") or []))],
        "tests": [{"ref": f"tests[{i}]", "command": "true",
                   "exit_code": 0, "observed": "ok"}
                  for i in range(len(contract.get("tests") or []))],
        "evidence": "the comparison passed",
    }
    return json.dumps(payload)


def is_error(response: dict) -> bool:
    return bool((response.get("result") or {}).get("isError"))


def file_report_as_worker(root: Path, report: str, *, command: str = "task-report",
                          extra: tuple = ()) -> dict:
    """The worker's channel: its own Bash running the engine CLI on a file."""
    path = root / ".workflow" / "scratch" / "report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report)
    env = dict(os.environ, PYTHONPATH=str(REPO), COMPILER_AGENT_ROLE="coder")
    env.pop("COMPILER_AGENT_MANAGER", None)
    proc = subprocess.run([sys.executable, "-m", "compiler_agent", "--root", str(root), "--json",
                           command, "--file", str(path), *extra],
                          cwd=root, env=env, capture_output=True, text=True, timeout=300)
    return json.loads(proc.stdout or "{}")


def test_initialize_lists_six_small_tools():
    eng = worker_project()
    server = Server(eng.ws.root)
    try:
        hello = server.request("initialize", {"protocolVersion": "2024-11-05"})
        assert hello["result"]["serverInfo"]["name"] == "compiler-workflow"
        assert hello["result"]["protocolVersion"] == "2024-11-05"
        tools = server.request("tools/list")["result"]["tools"]
        names = [t["name"] for t in tools]
        assert names == ["workflow_status", "workflow_dispatch", "workflow_task",
                         "workflow_advance", "workflow_job", "workflow_cli"]
        # the whole tool table the model carries in every session
        assert len(json.dumps(tools)) < 3000, len(json.dumps(tools))
        for tool in tools:
            assert tool["description"] and tool["inputSchema"]["type"] == "object"
            assert tool["inputSchema"].get("additionalProperties") is True
            assert not tool["inputSchema"].get("required")
        assert server.request("ping")["result"] == {}
        assert "error" in server.request("no/such/method")
    finally:
        server.close()


def test_task_delegation_round_trip_over_json_rpc():
    eng = worker_project()
    server = Server(eng.ws.root)
    try:
        resp = server.call("workflow_dispatch", {"ids": "T001"})   # a string, not a list
        assert not is_error(resp), tool_text(resp)
        dispatch = tool_payload(resp)
        assert dispatch["task_id"] == "T001"
        call = dispatch["agent_call"]
        assert set(call) == {"subagent_type", "description", "run_in_background", "prompt"}
        assert "task-report" in call["prompt"]          # the worker files through the CLI
        assert len(tool_text(resp)) < 4000
        source = read_sidecar(eng.ws.root, dispatch)
        # the worker's own Bash files the report; MCP never relays it
        filed = file_report_as_worker(eng.ws.root, report_for(source))
        assert filed["outcome"] == "COMPLETED", filed
        stats = tool_payload(server.call("workflow_cli", {"args": ["task-stats"]}))
        assert stats["outcomes"] == {"COMPLETED": 1}, stats
        nxt = tool_payload(server.call("workflow_dispatch", {"ids": ["T002"]}))
        assert nxt["task_id"] == "T002"
    finally:
        server.close()


def test_a_worker_cannot_run_manager_commands():
    eng = worker_project()
    env = dict(os.environ, PYTHONPATH=str(REPO), COMPILER_AGENT_ROLE="coder")
    env.pop("COMPILER_AGENT_MANAGER", None)
    proc = subprocess.run([sys.executable, "-m", "compiler_agent", "--root", str(eng.ws.root),
                           "--json", "advance", "--reason", "sneak"],
                          cwd=eng.ws.root, env=env, capture_output=True, text=True, timeout=120)
    assert "manager command" in proc.stdout + proc.stderr
    # a worker's own records stay open to it
    proc = subprocess.run([sys.executable, "-m", "compiler_agent", "--root", str(eng.ws.root),
                           "--json", "status"],
                          cwd=eng.ws.root, env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr


def test_tasks_are_created_and_amended_through_one_tool():
    eng = worker_project()
    server = Server(eng.ws.root)
    try:
        created = tool_payload(server.call("workflow_task", {
            "op": "create",
            "args": ["--goal", "lower the declared construct", "--capability", "coding",
                     "--input", "docs/compiler-agent/PLAN.md",
                     "--output", "compiler/lowering.py", "--output", "tests/test_lowering.py",
                     "--accept", "the declared construct lowers",
                     "--test", "tests/test_lowering.py", "--tag", "semantic-ir"],
            "unknown_key": 1}))
        assert created["outputs"] == ["compiler/lowering.py", "tests/test_lowering.py"], created
        amended = tool_payload(server.call("workflow_task", {
            "op": "amend", "id": "T002",
            "args": ["--reason", "name the comparison",
                     "--accept", "runs end to end, and the run is compared"]}))
        assert amended["acceptance"] == ["runs end to end, and the run is compared"], amended
        refused = server.call("workflow_task", {"op": "amend", "id": "T002",
                                                "args": ["--reason", " ", "--tag", "x"]})
        assert "error" in tool_payload(refused), tool_text(refused)
    finally:
        server.close()


def test_unknown_arguments_are_ignored_and_named():
    eng = worker_project()
    server = Server(eng.ws.root)
    try:
        resp = server.call("workflow_status", {"verbose": True})
        assert not is_error(resp)
        assert tool_payload(resp)["ignored_arguments"] == ["verbose"]
        bad = server.call("workflow_nope")
        assert is_error(bad) and "workflow_status" in tool_text(bad)
    finally:
        server.close()


def test_a_call_over_budget_returns_a_job_and_the_job_returns_the_result():
    eng = worker_project()
    server = Server(eng.ws.root, WORKFLOW_MCP_BUDGET_S="0")
    try:
        first = tool_payload(server.call("workflow_cli", {"args": "task-stats"}))
        assert first["still_running"] is True and first["job_id"], first
        polled = None
        for _ in range(20):
            polled = tool_payload(server.call("workflow_job", {"id": first["job_id"], "wait_s": 5}))
            if polled.get("result") is not None:
                break
        assert polled and polled["exit"] == 0, polled
        assert "outcomes" in polled["result"], polled
        listing = tool_payload(server.call("workflow_job", {}))
        assert any(j["id"] == first["job_id"] for j in listing["jobs"])
    finally:
        server.close()


def test_large_replies_are_bounded_and_spilled_to_a_file():
    eng = worker_project()
    server = Server(eng.ws.root)
    try:
        text = tool_text(server.call("workflow_cli", {"args": ["--help"]}))
        assert len(text) <= 4000, len(text)
        reply = json.loads(text)                   # still valid JSON
        path = reply["full_output"]
        assert (eng.ws.root / path).is_file()
        assert path.startswith(".workflow/out/")
        # the status board is bounded the same way and keeps its next action
        reply = server.call("workflow_status")
        assert len(tool_text(reply)) <= 4000
        assert "next_action" in tool_payload(reply)
    finally:
        server.close()


def test_architecture_review_delegation_over_json_rpc():
    from tests.test_review_delegation import review_project, verdict
    eng = review_project()
    server = Server(eng.ws.root)
    try:
        resp = server.call("workflow_dispatch", {"kind": "review"})
        assert not is_error(resp), tool_text(resp)
        dispatch = tool_payload(resp)
        assert dispatch["gate"] == "G3"
        assert "review-report" in dispatch["agent_call"]["prompt"]
        assert len(tool_text(resp)) < 4000
        filed = file_report_as_worker(
            eng.ws.root,
            verdict("REQUEST_CHANGES", findings=[{"severity": "high", "area": "coverage",
                                                  "evidence": "P0 feature with no task",
                                                  "required_change": "add a covering task"}]),
            command="review-report", extra=("--agent-id", "agent_reviewer_probe"))
        assert filed["review"]["decision"] == "REQUEST_CHANGES", filed
    finally:
        server.close()


def test_the_manager_cli_reference_is_current():
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen_cli_reference", REPO / "tools" / "gen_cli_reference.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.OUT.read_text() == module.render(), "run tools/gen_cli_reference.py"


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
