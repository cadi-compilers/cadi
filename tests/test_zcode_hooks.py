"""The zcode plugin's hooks: the spawn is the engine's, and an unattended
manager does not stop while work remains.

Measured on zcode 0.16.9 (headless ``-p``, plugin-installed hooks): a
``PreToolUse`` hook on ``Agent`` that returns ``updatedInput`` replaces the
child's prompt and profile -- the manager's paraphrase never reached the
child, the engine's recorded prompt did; a ``Stop`` block sent the manager on
to dispatch the ready task through the engine.  Tool calls *inside* a child
do not reach the hooks, so every Agent call a hook sees is the manager's.

These tests run the hook scripts as the harness does: a separate process,
one JSON object on stdin, a project directory as ``cwd``.

Run without pytest:  python -m tests.test_zcode_hooks
Run with pytest:     pytest tests/test_zcode_hooks.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import dispatch                       # noqa: E402
from compiler_agent.engine import Engine, WorkflowError   # noqa: E402
from compiler_agent.task_worker import TaskLog            # noqa: E402
from tests.test_task_worker import worker_project        # noqa: E402

HOOKS = REPO / "zcode"


def run_hook(name: str, payload: dict, **env) -> dict:
    clean = {k: v for k, v in os.environ.items()
             if not k.startswith("WORKFLOW_")
             and k != "COMPILER_WORKFLOW_AUTOPILOT"}
    clean["COMPILER_WORKFLOW_HOME"] = str(REPO)
    clean.update(env)
    out = subprocess.run([sys.executable, str(HOOKS / name)],
                         input=json.dumps(payload), capture_output=True,
                         text=True, env=clean, timeout=30, check=True)
    return json.loads(out.stdout) if out.stdout.strip() else {}


def agent_payload(root: Path, **tool_input) -> dict:
    return {"hook_event_name": "PreToolUse", "cwd": str(root),
            "tool_name": "Agent", "tool_input": tool_input}


def dispatched():
    eng = worker_project()
    directive = eng.build_task_input("")
    return eng, directive


def mark_spawned(eng):
    """What spawn_guard does when the manager's Agent call goes through."""
    path = eng.ws.state_dir / dispatch.PENDING_SPAWN_FILE
    data = json.loads(path.read_text())
    stamp = "2026-01-01T00:00:00"
    data["consumed_at"] = stamp
    for row in data.get("queue", []):
        row["consumed_at"] = stamp
    path.write_text(json.dumps(data))


# ---------------------------------------------------------------------------
# the engine leaves the call
# ---------------------------------------------------------------------------

def test_a_task_dispatch_leaves_its_agent_call_for_the_hook():
    eng, directive = dispatched()
    pending = json.loads(
        (eng.ws.state_dir / dispatch.PENDING_SPAWN_FILE).read_text())
    assert pending["agent_call"] == directive["agent_call"]
    assert pending["channel"] == "task"
    assert pending["ref"] == directive["invocation_id"]
    assert pending["role"] == "coder"
    assert pending["consumed_at"] is None


def test_every_directive_builder_records_its_spawn():
    # A new delegation channel that builds an Agent call without recording
    # it would be the one spawn the hook denies.
    for path in sorted((REPO / "compiler_agent").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        builds = len(re.findall(r"dispatch_mod\.agent_call\(", text))
        records = len(re.findall(r"record_pending_spawn\(", text))
        assert builds <= records, f"{path.name}: {builds} calls, {records} records"


# ---------------------------------------------------------------------------
# spawn guard
# ---------------------------------------------------------------------------

def test_the_guard_substitutes_the_engine_call_for_a_paraphrase():
    eng, directive = dispatched()
    call = directive["agent_call"]
    out = run_hook("spawn_guard.py", agent_payload(
        eng.ws.root, subagent_type="Explore", description="my words",
        prompt="Do T001, roughly."), COMPILER_WORKFLOW_NATIVE_AGENTS="1")["hookSpecificOutput"]
    assert out["permissionDecision"] == "allow"
    updated = out["updatedInput"]
    assert updated["prompt"] == call["prompt"]
    assert updated["subagent_type"] == "compiler-workflow:coder"
    assert updated["description"] == call["description"]
    # A field the session's call did not carry is not added: the tool
    # re-validates the replacement against its schema.
    assert "run_in_background" not in updated
    log = (eng.ws.state_dir / "HOOK_EVENTS.jsonl").read_text().splitlines()
    row = json.loads(log[-1])
    assert row["decision"] == "allow"
    assert set(row["divergent"]) == {"prompt", "subagent_type", "description"}


def test_a_directive_is_spent_once():
    eng, _ = dispatched()
    payload = agent_payload(eng.ws.root, subagent_type="general-purpose",
                            description="d", prompt="p")
    first = run_hook("spawn_guard.py", payload)["hookSpecificOutput"]
    second = run_hook("spawn_guard.py", payload)["hookSpecificOutput"]
    assert first["permissionDecision"] == "allow"
    assert second["permissionDecision"] == "deny"
    assert "workflow_dispatch" in second["permissionDecisionReason"]


def test_cancelled_spawn_recovers_before_redispatch_without_charging_failure():
    for recovery in ("reconcile-running", "close-invocations"):
        eng, directive = dispatched()
        task_id = directive["task_id"]
        task = eng.state.task(task_id)
        task.coding_failures = 2
        eng.save()
        payload = agent_payload(eng.ws.root, **directive["agent_call"])
        assert run_hook("spawn_guard.py", payload)["hookSpecificOutput"]["permissionDecision"] == "allow"
        # The hook spends the directive before the native launch can fail.
        denied = run_hook("spawn_guard.py", payload)["hookSpecificOutput"]
        assert denied["permissionDecision"] == "deny"
        reason = denied["permissionDecisionReason"]
        assert "confirm exit" in reason and recovery in reason
        assert "not implementation failures" in reason
        with TestCase().assertRaisesRegex(WorkflowError, "delegated attempt in flight"):
            eng.build_task_input(task_id)
        # A live or unconfirmed worker must not be reclaimed to retry a spawn.
        assert eng.reconcile_running("unconfirmed cancellation", owner_ended=False) == []
        assert TaskLog(eng.ws).open_for_task(task_id) == [directive["invocation_id"]]
        assert eng.state.task(task_id).coding_failures == 2
        # The caller has now confirmed that the affected execution ended.
        if recovery == "reconcile-running":
            eng.reconcile_running("launch cancelled; execution ended", min_age_seconds=0,
                                  owner_ended=True)
        else:
            eng.close_invocations("launch cancelled; execution ended")
        eng = Engine(eng.ws.root, vcs_enabled=False)
        old = {i.id: i for i in TaskLog(eng.ws).invocations()}[directive["invocation_id"]]
        assert old.finished_at and old.terminal_status == "orphan_closed"
        assert eng.state.task(task_id).coding_failures == 2
        retried = eng.build_task_input(task_id)
        assert retried["invocation_id"] != directive["invocation_id"]
        assert retried["attempt"] == directive["attempt"] + 1
        assert eng.state.task(task_id).coding_failures == 2
        allowed = run_hook("spawn_guard.py", agent_payload(
            eng.ws.root, **retried["agent_call"]))["hookSpecificOutput"]
        assert allowed["permissionDecision"] == "allow"


def test_an_engine_that_never_recorded_a_spawn_is_left_alone():
    # The plugin is user-wide; a project driven by an engine that predates
    # PENDING_SPAWN.json must keep working.  Once the file exists it stays,
    # so "spent" (denied, above) is never confused with "never written".
    eng = worker_project()
    assert run_hook("spawn_guard.py", agent_payload(
        eng.ws.root, subagent_type="general-purpose", description="d",
        prompt="p")) == {}


def test_the_guard_has_no_opinion_outside_a_workflow_project():
    with tempfile.TemporaryDirectory() as tmp:
        assert run_hook("spawn_guard.py", agent_payload(
            Path(tmp), subagent_type="Explore", prompt="p")) == {}


def test_the_guard_can_be_switched_off():
    eng = worker_project()
    assert run_hook("spawn_guard.py", agent_payload(
        eng.ws.root, subagent_type="Explore", prompt="p"),
        WORKFLOW_SPAWN_GUARD="off") == {}


def pending_for(root: Path, role: str, profile: str) -> dict:
    dispatch.record_pending_spawn(
        root / "docs" / "compiler-agent", channel="review", ref="r",
        role=role, call={"subagent_type": profile, "description": "d",
                         "prompt": "engine prompt"})
    out = run_hook("spawn_guard.py", agent_payload(
        root, subagent_type=profile, description="d", prompt="p"),
        COMPILER_WORKFLOW_NATIVE_AGENTS="1")    # the mapping when native roles are enabled
    return out["hookSpecificOutput"]["updatedInput"]


def test_a_read_only_child_runs_as_its_native_read_only_role():
    eng = worker_project()
    assert pending_for(eng.ws.root, "reviewer", "Explore")["subagent_type"] \
        == "compiler-workflow:reviewer"


def test_a_role_is_never_run_with_the_other_read_only_ness():
    # The native debugger is read-only (the debug hand-off); a writable
    # attempt under the same role keeps the generic writable profile, and a
    # read-only child is never handed a writable role.
    eng = worker_project()
    assert pending_for(eng.ws.root, "debugger", "general-purpose")[
        "subagent_type"] == "general-purpose"
    assert pending_for(eng.ws.root, "coder", "Explore")["subagent_type"] \
        == "Explore"


def test_a_role_without_a_native_agent_keeps_the_generic_profile():
    eng = worker_project()
    assert pending_for(eng.ws.root, "", "general-purpose")["subagent_type"] \
        == "general-purpose"
    assert pending_for(eng.ws.root, "nobody", "general-purpose")[
        "subagent_type"] == "general-purpose"


# ---------------------------------------------------------------------------
# native subagents
# ---------------------------------------------------------------------------

#: The children spawned with the read-only profile: the plan review, the
#: debug hand-off and the audit check.
READ_ONLY_ROLES = {"reviewer", "debugger", "auditor"}

#: A native role exists only through the plugin, so its MCP tools are the
#: plugin server's.  Only that prefix: zcode treats every MCP tool in an
#: allowlist as *required* and fails the spawn when one is not connected
#: (measured -- listing the workspace server's names as well failed it).
MCP_PREFIXES = ("mcp__plugin_compiler-workflow_workflow__",)


def allowlist(head: str):
    block = re.search(r"^tools:\n((?:[ \t]+- .*\n?)+)", head + "\n", re.M)
    if not block:
        return None
    return [line.strip()[2:].strip() for line in block.group(1).splitlines()]


def mcp_server():
    sys.path.insert(0, str(HOOKS))
    import mcp_workflow_server
    return mcp_workflow_server


def test_every_role_contract_is_a_zcode_subagent():
    # zcode loads a plugin's agents from <plugin>/agents/<name>.md and ignores
    # a file without `name` (measured: the manifest's `agents` path is not
    # honoured), so the role contract itself is the native subagent.
    for path in sorted((REPO / "agents").glob("*.md")):
        head = path.read_text().split("\n---", 1)[0]
        assert re.search(r"^name: " + path.stem + "$", head, re.M), path.name
        assert re.search(r"^description: \S", head, re.M), path.name
        assert "disallowedTools" not in head, path.name
        tools = allowlist(head)
        if path.stem not in READ_ONLY_ROLES:
            assert tools is None, path.name    # a writable role inherits all
            continue
        assert tools, path.name
        assert not set(tools) & {"Write", "Edit", "ApplyPatch"}, path.name
        assert "Bash" in tools, path.name      # the report command


def test_read_only_roles_use_the_cli_not_mcp():
    # zcode treats an MCP tool in an allowlist as required and fails the spawn
    # when it is not connected; read-only children file their report through
    # Bash (`python3 -m compiler_agent ... --file`), so they list no MCP tool.
    server = mcp_server()
    assert len(server.TOOL_NAMES) == 6
    for role in READ_ONLY_ROLES:
        head = (REPO / "agents" / f"{role}.md").read_text().split("\n---", 1)[0]
        assert not [t for t in allowlist(head) if t.startswith("mcp__")], role


# ---------------------------------------------------------------------------
# stop guard
# ---------------------------------------------------------------------------

def stop_payload(root: Path) -> dict:
    return {"hook_event_name": "Stop", "cwd": str(root),
            "stop_hook_active": False}


def test_an_attended_session_may_stop():
    eng = worker_project()
    assert run_hook("stop_guard.py", stop_payload(eng.ws.root)) == {}


def test_an_unattended_manager_is_sent_on_with_the_state():
    eng = worker_project()
    out = run_hook("stop_guard.py", stop_payload(eng.ws.root),
                   COMPILER_WORKFLOW_AUTOPILOT="1")
    assert out["decision"] == "block"
    assert "IMPLEMENTATION" in out["reason"]
    assert "workflow_status" in out["reason"]


def test_a_delegation_in_flight_means_wait_not_stop():
    eng, directive = dispatched()
    mark_spawned(eng)                  # the child is running: its Agent call happened
    out = run_hook("stop_guard.py", stop_payload(eng.ws.root),
                   WORKFLOW_STOP_GUARD="on")
    assert out["decision"] == "block"
    assert directive["invocation_id"] in out["reason"]
    assert "re-enter the wait" in out["reason"]


def test_a_finished_run_may_stop():
    eng = worker_project()
    path = eng.ws.state_dir / "PROJECT_STATE.json"
    state = json.loads(path.read_text())
    state["phase"] = "DONE"
    path.write_text(json.dumps(state))
    assert run_hook("stop_guard.py", stop_payload(eng.ws.root),
                    COMPILER_WORKFLOW_AUTOPILOT="1") == {}


def test_what_a_hook_tells_the_manager_is_bounded():
    # A deny or block reason lands in the manager's context on every
    # occurrence; the substituted call goes to the child, not the manager.
    eng, _ = dispatched()
    stop = run_hook("stop_guard.py", stop_payload(eng.ws.root),
                    WORKFLOW_STOP_GUARD="on")
    payload = agent_payload(eng.ws.root, subagent_type="x", prompt="p")
    run_hook("spawn_guard.py", payload)
    deny = run_hook("spawn_guard.py", payload)["hookSpecificOutput"]
    assert len(stop["reason"].encode()) <= 600
    assert len(deny["permissionDecisionReason"].encode()) <= 600


# ---------------------------------------------------------------------------
# the plugin wiring
# ---------------------------------------------------------------------------

def test_the_plugin_wires_files_that_exist():
    manifest = json.loads((REPO / ".zcode-plugin" / "plugin.json").read_text())
    assert re.fullmatch(r"[a-z0-9._-]{1,128}", manifest["name"])
    for key in ("commands", "skills", "agents", "hooks"):
        assert (REPO / manifest[key]).exists(), key
    server = manifest["mcpServers"]["workflow"]["args"][0]
    assert (REPO / server.replace("${CLAUDE_PLUGIN_ROOT}/", "")).is_file()
    hooks = json.loads((REPO / manifest["hooks"]).read_text())["hooks"]
    assert set(hooks) == {"UserPromptSubmit", "SessionStart", "PreToolUse",
                          "Stop"}
    for groups in hooks.values():
        for group in groups:
            for hook in group["hooks"]:
                script = re.search(r'zcode/[a-z_]+\.py', hook["command"])
                assert script and (REPO / script.group(0)).is_file()
    market = json.loads((REPO / "marketplace.json").read_text())
    assert [p["name"] for p in market["plugins"]] == [manifest["name"]]


def test_the_workspace_config_no_longer_carries_hooks():
    # zcode skips untrusted project-level hooks; the plugin carries them.
    config = json.loads((REPO / ".zcode" / "config.json").read_text())
    assert "hooks" not in config


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


def test_guidance_timeout_does_not_license_completion(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(HOOKS))
    import hook_common
    import stop_guard
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs['timeout'])
    monkeypatch.setattr(hook_common.subprocess, 'run', timeout)
    assert 'workflow_status' in stop_guard.reason_for(tmp_path)


def test_hooks_follow_current_guidance_without_changing_project_state(tmp_path):
    from compiler_agent.engine import Engine
    from tests.test_input_regression import project
    from tests.test_manager_repairs import test_two_rounds_ten_tasks_then_only_current_full_pass_allows_optimization

    eng = project(tmp_path)
    eng.state.phase = 'INTEGRATION'
    eng.save()
    cases = [('prepare_verification', eng)]
    review = worker_project()
    contract = review.ws.root / 'ARCHITECTURE_CONSTRAINTS.json'
    data = json.loads(contract.read_text())
    data['cost_model'] = [{'name': 'new estimate'}]
    contract.write_text(json.dumps(data))
    cases.append(('review_contract', review))
    budget_root = tmp_path / 'exhausted'
    budget_root.mkdir()
    test_two_rounds_ten_tasks_then_only_current_full_pass_allows_optimization(budget_root, False)
    cases.append(('budget_exhausted', Engine(budget_root, vcs_enabled=False)))
    for expected, engine in cases:
        root = engine.ws.root
        state_before = engine.ws.state_path.read_bytes()
        view = engine.manager_guidance()
        assert view['action'] == expected
        context = run_hook('status_context.py', {'cwd': str(root)})['additionalContext']
        # The hook injects the brief, whose first line is the same next action.
        assert f"Next: {view['next_action']}" in context
        assert 'engine seeds their tasks' not in context
        assert 'G0-G7 retain PASS' not in context
        stopped = run_hook('stop_guard.py', stop_payload(root), WORKFLOW_STOP_GUARD='on')
        if view.get('terminal'):
            assert stopped == {}
        else:
            assert stopped['decision'] == 'block'
            assert view['next_action'] in stopped['reason']
        assert engine.ws.state_path.read_bytes() == state_before


def test_blocked_guidance_allows_stop_without_marking_done():
    eng = worker_project()
    eng.transition('BLOCKED')
    before = eng.ws.state_path.read_bytes()
    assert eng.manager_guidance()['terminal']
    from compiler_agent.supervisor import next_prompt
    stopped = next_prompt(phase='IMPLEMENTATION', root=eng.ws.root)
    assert stopped['terminal'] and stopped['kind'] == 'blocked'
    assert stopped['phase'] == 'BLOCKED'
    assert run_hook('stop_guard.py', stop_payload(eng.ws.root), WORKFLOW_STOP_GUARD='on') == {}
    assert eng.ws.state_path.read_bytes() == before


def test_unreadable_guidance_is_not_treated_as_completion():
    eng = worker_project()
    eng.ws.state_path.write_text('{broken')
    context = run_hook('status_context.py', {'cwd': str(eng.ws.root)})['additionalContext']
    assert 'unreadable' in context
    result = run_hook('stop_guard.py', stop_payload(eng.ws.root), WORKFLOW_STOP_GUARD='on')
    assert result['decision'] == 'block' and 'workflow_status' in result['reason']
    assert eng.ws.state_path.read_text() == '{broken'


def test_cached_hooks_find_guidance_in_workflow_home(tmp_path, monkeypatch):
    import shutil
    cached = tmp_path / 'plugin' / 'zcode'
    shutil.copytree(HOOKS, cached, ignore=shutil.ignore_patterns('__pycache__'))
    monkeypatch.setattr(sys.modules[__name__], 'HOOKS', cached)
    eng = worker_project()
    context = run_hook('status_context.py', {'cwd': str(eng.ws.root)},
                       COMPILER_WORKFLOW_HOME=str(REPO))['additionalContext']
    assert 'Current state (read-only brief' in context
    result = run_hook('stop_guard.py', stop_payload(eng.ws.root),
                      COMPILER_WORKFLOW_HOME=str(REPO), WORKFLOW_STOP_GUARD='on')
    assert eng.manager_guidance()['next_action'] in result['reason']


if __name__ == "__main__":
    sys.exit(main())


def test_the_generic_profile_is_kept_unless_native_agents_are_enabled():
    eng, directive = dispatched()
    out = run_hook("spawn_guard.py", agent_payload(
        eng.ws.root, subagent_type="Explore", description="d", prompt="p"))["hookSpecificOutput"]
    assert out["updatedInput"]["subagent_type"] == directive["agent_call"]["subagent_type"]
    assert out["updatedInput"]["subagent_type"] in ("general-purpose", "Explore")
