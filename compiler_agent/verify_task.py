"""Re-run a finished task's declared tests in the background (the program measures).

The worker's report says what it ran; this job runs the task's own declared
tests again with the contract's ``test_command`` on the main tree after the
report landed.  A failure never rejects the report: it opens a judgment point
for the manager.  The state lock is held only to read the request and to
record the result, never while tests run.
"""
from __future__ import annotations

import shlex
from pathlib import Path
from typing import Dict, List

TIMEOUT_S = 900
KEY = "verifications"


def plan(engine, task) -> List[str]:
    """The commands to run for ``task`` (empty when nothing is declared)."""
    from .architecture import load
    data = load(engine.ws.root) or {}
    template = str(data.get("test_command") or "").strip()
    tests = [t for t in task.tests if (engine.ws.root / t).is_file()]
    if not template or not tests:
        return []
    if "{test}" in template:
        return [template.replace("{test}", shlex.quote(t)) for t in tests]
    return [template]


def run(root, task_id: str) -> Dict[str, object]:
    from . import judgment
    from .architecture import _execute
    from .engine import Engine
    from .model import _now
    from .store import Workspace
    ws = Workspace(root)
    with ws.lock():
        engine = Engine(root)
        task = engine.state.task(task_id)
        commands = plan(engine, task) if task else []
    if not commands:
        return {"task_id": task_id, "state": "nothing declared to run"}
    results = []
    for command in commands:
        outcome = _execute(command, Path(root), TIMEOUT_S)
        results.append({"command": command, "exit_code": outcome.get("exit_code"),
                        "timed_out": outcome.get("timed_out"),
                        "output": str(outcome.get("output", ""))[-600:]})
    passed = all(r["exit_code"] == 0 and not r["timed_out"] for r in results)
    with ws.lock():
        engine = Engine(root)
        engine.state.workload.setdefault(KEY, {})[task_id] = {
            "at": _now(), "passed": passed,
            "results": [{k: r[k] for k in ("command", "exit_code", "timed_out")} for r in results]}
        if not passed:
            failed = [r["command"] for r in results if r["exit_code"] != 0 or r["timed_out"]]
            judgment.add(engine.state, "verification", task_id,
                         f"engine re-run of the declared tests failed: {'; '.join(failed)[:300]}")
        engine.save()
    return {"task_id": task_id, "state": "recorded", "passed": passed, "results": results}
