"""What every zcode hook of this workflow needs: the payload, the project, the
state, and a record of what the hook decided.

Hooks read persisted state. Status and stop hooks obtain the existing read-only
manager guidance through the CLI with a bounded wait; the spawn hook does not
load the engine. Only hook logs and spawn-consumption records are written.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: Every decision a hook takes is appended here, so a run's record shows not
#: only what was enforced but how often the session tried something else.
HOOK_LOG = "HOOK_EVENTS.jsonl"


def read_payload() -> dict:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def workflow_home() -> Path:
    env = os.environ.get("COMPILER_WORKFLOW_HOME")
    if env and (Path(env) / "compiler_agent").is_dir():
        return Path(env)
    for parent in HERE.parents:
        if (parent / "compiler_agent").is_dir():
            return parent
    return HERE.parent


def load_guidance(root: Path) -> dict:
    """Read the same decision as workflow_status, without advancing or saving."""
    home = workflow_home()
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(home), env.get("PYTHONPATH"))))
    result = subprocess.run(
        [sys.executable, "-m", "compiler_agent", "--root", str(root), "--json", "status"],
        cwd=home, env=env, capture_output=True, text=True, check=True, timeout=10)
    view = json.loads(result.stdout)["next_action"]
    if not isinstance(view, dict) or not view.get("action") or not view.get("next_action"):
        raise ValueError("workflow_status returned no manager guidance")
    return view


OPT_COMMAND = "/workflow-optimize"
OPT_POINTER = Path(".workflow") / "OPT_CAMPAIGN.json"


def _opt_project(root: Path) -> Path:
    pointer = Path(root) / OPT_POINTER
    try:
        return Path(json.loads(pointer.read_text())["project"])
    except (OSError, ValueError, KeyError, TypeError):
        return Path(root)


def optimize_session(root: Path, payload: dict, *, mark: bool = False) -> bool:
    """Whether this zcode session is a ``/workflow-optimize`` session, not the manager's.

    Signals, any of which suffices: ``COMPILER_WORKFLOW_SESSION=optimize`` in
    the session's environment; a session cwd inside an optimization worktree
    (it carries ``.workflow/OPT_CAMPAIGN.json``); or a session id that issued
    ``/workflow-optimize`` earlier (``mark=True`` records it from the prompt).
    """
    if os.environ.get("COMPILER_WORKFLOW_SESSION", "").strip().lower() == "optimize":
        return True
    if (Path(root) / OPT_POINTER).is_file():
        return True
    session = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
    if not session or "/" in session or session.startswith("."):
        return False
    marker = _opt_project(root) / ".workflow" / "opt" / "sessions" / session
    if marker.is_file():
        return True
    prompt = str(payload.get("prompt") or "").lstrip()
    if mark and prompt.startswith(OPT_COMMAND):
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(now())
        except OSError:
            pass
        return True
    return False


def load_opt_brief(root: Path) -> str:
    """The optimization campaign's brief, from this plugin's own engine copy."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(HERE.parent), env.get("PYTHONPATH"))))
    try:
        result = subprocess.run(
            [sys.executable, "-m", "compiler_agent", "--root", str(root), "opt-brief"],
            cwd=str(root), env=env, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def load_brief(root: Path) -> dict:
    """The manager's brief (next action, judgment points, open loops, decisions)."""
    home = workflow_home()
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(home), env.get("PYTHONPATH"))))
    result = subprocess.run(
        [sys.executable, "-m", "compiler_agent", "--root", str(root), "--json", "brief"],
        cwd=home, env=env, capture_output=True, text=True, check=True, timeout=12)
    brief = json.loads(result.stdout)
    if not isinstance(brief, dict) or not brief.get("text"):
        raise ValueError("brief returned nothing")
    return brief


def project_root(payload: dict) -> Path:
    # The hook input carries the session cwd; the expanded
    # ${ZCODE_PROJECT_DIR} / ${CLAUDE_PROJECT_DIR} environment variable and
    # the process cwd are the fallbacks.
    if payload.get("cwd"):
        return Path(payload["cwd"])
    for key in ("ZCODE_PROJECT_DIR", "CLAUDE_PROJECT_DIR"):
        value = os.environ.get(key)
        if value:
            return Path(value)
    return Path.cwd()


def state_dir(root: Path) -> Path:
    return root / "docs" / "compiler-agent"


def load_state(root: Path) -> dict | None:
    """The project's state, ``None`` when this is not a workflow project.

    An unreadable state file is returned as ``{}`` -- the project *is* a
    workflow project, and a guard must not mistake it for "no workflow".
    """
    path = state_dir(root) / "PROJECT_STATE.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def open_delegation(root: Path) -> dict | None:
    """The open task-worker invocation, read from the sidecar ledger."""
    path = state_dir(root) / "TASK_INVOCATIONS.jsonl"
    if not path.is_file():
        return None
    merged: dict[str, dict] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("id"):
                merged[str(row["id"])] = row
    except OSError:
        return None
    for row in merged.values():
        if not row.get("finished_at"):
            return row
    return None


def enabled(name: str) -> bool:
    """A guard is on unless ``WORKFLOW_<NAME>=off``."""
    return os.environ.get(f"WORKFLOW_{name}", "").strip().lower() != "off"


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def log_event(root: Path, **row) -> None:
    path = state_dir(root) / HOOK_LOG
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": now(), **row}) + "\n")
    except OSError:
        pass


def emit(obj: dict) -> int:
    print(json.dumps(obj))
    return 0
