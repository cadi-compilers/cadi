#!/usr/bin/env python3
"""workflow — the lightweight zcode MCP adapter for the compiler workflow.

The manager's control panel, nothing more.  All policy lives in the engine
(``compiler_agent/``); this file only turns six tool calls into engine CLI
commands.  Measured problems with the previous 48-tool adapter, and what this
one does instead:

- 48 tools / 31 KB of schemas in every session, 21 of them documented nowhere
  -> six tools; every other command goes through ``workflow_cli`` and is
  documented in ``skills/workflow-manager/references/cli.md``.
- 11 of 17 failed calls were inputSchema rejections -> permissive schemas;
  arguments are coerced (``"T5"`` -> ``["T5"]``), unknown keys are ignored
  and named in the reply.
- zcode cancels an MCP call after 30 s while attack checks, acceptance runs
  and regressions take minutes -> every engine command runs as a detached job
  (``compiler_agent/jobs.py``); a call waits at most 20 s and otherwise
  returns a job id to poll with ``workflow_job``.
- 9-50 KB replies -> at most ~4 KB; the full reply is written under
  ``.workflow/out/`` and its path returned.
- the official SDK variant needed a venv the plugin's ``python3`` did not
  have -> standard library only, newline-delimited JSON-RPC 2.0.

Workers and read-only roles never use MCP: they file reports and records with
``python3 -m compiler_agent ... --file`` through Bash (see the dispatch
prompt).  Engine commands started here carry ``COMPILER_AGENT_MANAGER=1``.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "compiler-workflow", "version": "2.0.0"}

HERE = Path(__file__).resolve().parent
CALL_BUDGET_S = float(os.environ.get("WORKFLOW_MCP_BUDGET_S") or 20.0)
OUTPUT_CAP = 4000


def workflow_home() -> str:
    """Where the engine (``compiler_agent/``) lives."""
    env = os.environ.get("COMPILER_WORKFLOW_HOME")
    if env and (Path(env) / "compiler_agent").is_dir():
        return env
    for parent in HERE.parents:
        if (parent / "compiler_agent").is_dir():
            return str(parent)
    return str(HERE.parent)


sys.path.insert(0, workflow_home())
from compiler_agent import jobs  # noqa: E402  (standard library only)


def project_root() -> str:
    """The project being built (zcode starts the server in the workspace)."""
    return os.environ.get("COMPILER_PROJECT_ROOT") or os.getcwd()


def project_env(root: str) -> Dict[str, str]:
    """The environment for engine commands: ours + the project's ``.env``."""
    env = dict(os.environ)
    path = Path(root) / ".env"
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError:
        text = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key.isidentifier():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        env.setdefault(key, value)
    home = workflow_home()
    env["PYTHONPATH"] = os.pathsep.join(p for p in (home, env.get("PYTHONPATH", "")) if p)
    env["COMPILER_WORKFLOW_HOME"] = home
    env["COMPILER_AGENT_MANAGER"] = "1"
    return env


# ---------------------------------------------------------------------------
# lenient argument handling
# ---------------------------------------------------------------------------

def as_list(value: Any) -> List[str]:
    """None -> [], "T1, T2" / "T1 T2" -> ["T1", "T2"], [..] -> [str, ..]."""
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v).strip()]
    return [v for v in str(value).replace(",", " ").split() if v]


def as_args(value: Any) -> List[str]:
    """CLI arguments: a list is taken as is, a string is shell-split."""
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return shlex.split(str(value))


def as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# running engine commands as bounded jobs
# ---------------------------------------------------------------------------

class Deadline:
    def __init__(self, seconds: float = CALL_BUDGET_S):
        self.end = time.monotonic() + seconds

    def left(self) -> float:
        return max(0.0, self.end - time.monotonic())


def engine(args: List[str], deadline: Deadline, *, kind: str = "engine") -> Dict[str, Any]:
    """Run one engine command as a job; wait inside the call's budget."""
    root = project_root()
    argv = [sys.executable, "-m", "compiler_agent", "--root", root, "--json", *args]
    job_id = jobs.start(root, argv, kind=kind, cwd=workflow_home(), env=project_env(root),
                        label=" ".join(args[:3]))
    state = jobs.wait(root, job_id, deadline.left(), tail=0)
    if state.get("state") != "done":
        return {"job_id": job_id, "still_running": True, "command": args[:3],
                "next": "call workflow_job with this job_id (waits up to 20 s per call)"}
    return job_result(root, job_id, state)


def job_result(root: str, job_id: str, state: Dict[str, Any]) -> Dict[str, Any]:
    text = jobs.stdout(root, job_id).strip()
    if state.get("exit") not in (0, None) and not text:
        err = jobs.status(root, job_id, tail=1500).get("stderr", "")
        raise RuntimeError(f"compiler_agent exited {state.get('exit')}: {str(err).strip()}")
    if not text:
        return {}
    try:
        return json.loads(text)
    except ValueError:
        return {"output": text}


# ---------------------------------------------------------------------------
# bounded replies
# ---------------------------------------------------------------------------

def spill(tool: str, body: str) -> str:
    directory = Path(project_root()) / jobs.RUNTIME_DIRNAME / "out"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{tool}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.json"
    path.write_text(body)
    try:
        return str(path.relative_to(project_root()))
    except ValueError:
        return str(path)


def compact(value: Any, budget: int) -> Any:
    """Keep the shape and the small fields; replace large ones by a size note."""
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, item in value.items():
            text = json.dumps(item, default=str)
            if len(text) <= max(200, budget // 6):
                out[key] = item
            elif isinstance(item, (dict, list)):
                out[key] = compact(item, budget // 3)
            else:
                out[key] = str(item)[: budget // 6] + f"… ({len(text)} chars)"
        return out
    if isinstance(value, list):
        if len(json.dumps(value, default=str)) <= budget:
            return value
        kept: List[Any] = []
        for item in value:
            if len(json.dumps(kept + [item], default=str)) > budget:
                break
            kept.append(item)
        return kept + [f"… {len(value) - len(kept)} more"]
    return value


def bounded(tool: str, result: Any, cap: int = OUTPUT_CAP) -> str:
    body = result if isinstance(result, str) else json.dumps(result, indent=1, default=str)
    if len(body) <= cap:
        return body
    path = spill(tool, body)
    note = f"{len(body)} chars; read this file for the rest"
    if isinstance(result, (dict, list)):
        # Stay valid JSON: shrink the per-field budget until it fits.
        budget = cap - 300
        while True:
            short = compact(result, budget)
            wrapped = (dict(short, full_output=path, full_output_note=note) if isinstance(short, dict)
                       else {"items": short, "full_output": path, "full_output_note": note})
            text = json.dumps(wrapped, separators=(",", ":"), default=str)
            if len(text) <= cap:
                return text
            if budget < 400:
                # Last resort: the scalar fields only, plus where the rest is.
                if isinstance(result, dict):
                    small = {k: v for k, v in result.items()
                             if (not isinstance(v, (dict, list)) and len(str(v)) <= 200)
                             or k == "ignored_arguments"}
                    na = result.get("next_action")
                    if isinstance(na, dict):
                        small["next_action"] = {k: na.get(k) for k in ("action", "next_action")}
                    text = json.dumps(dict(small, full_output=path, full_output_note=note),
                                      separators=(",", ":"), default=str)
                    if len(text) <= cap:
                        return text
                return json.dumps({"full_output": path, "full_output_note": note})
            budget = int(budget * 0.7)
    return body[: cap - 200] + f"…\n[full output ({note}): {path}]"


# ---------------------------------------------------------------------------
# the six tools
# ---------------------------------------------------------------------------

def t_status(p: Dict[str, Any], d: Deadline) -> Any:
    """The manager's brief (``compiler_agent/brief.py``); the full status on request."""
    if p.get("full"):
        return engine(["status"], d)
    out = engine(["brief"], d)
    if isinstance(out, dict):
        out.pop("text", None)
    return out


DISPATCH_KINDS = {"task", "review", "debug", "audit"}


def t_dispatch(p: Dict[str, Any], d: Deadline) -> Any:
    kind = str(p.get("kind") or "task").lower()
    if kind not in DISPATCH_KINDS:
        kind = "task"
    ids = as_list(p.get("ids", p.get("id")))
    extra = as_args(p.get("args"))
    if kind != "audit":
        record_reason(p, d, f"dispatch {kind} {' '.join(ids)}".strip())
    if kind == "review":
        return engine(["review-input", *extra], d)
    if kind == "audit":
        trigger = str(p.get("trigger") or "drive")
        return engine(["audit-input", "--trigger", trigger,
                       "--reason", str(p.get("reason") or ""), *extra], d)
    if kind == "debug":
        if not ids:
            raise ValueError("debug dispatch needs the task id (ids)")
        return engine(["debug-input", "--id", ids[0], "--trigger", "explicit",
                       "--hint", str(p.get("hint") or ""), *extra], d)
    runs = ids or [""] * max(1, min(as_int(p.get("n"), 1), 3))
    results = []
    for task_id in runs:
        if d.left() <= 0:
            results.append({"id": task_id, "skipped": "call budget used; dispatch it in the next call"})
            continue
        args = ["task-dispatch", *(["--id", task_id] if task_id else []), *extra]
        try:
            results.append(engine(args, d))
        except Exception as exc:  # noqa: BLE001 - one refusal must not hide the others
            results.append({"id": task_id, "error": str(exc)})
    return results[0] if len(results) == 1 else {"dispatched": results}


TASK_OPS = {
    "create": "task", "submit": "task-submit", "amend": "task-amend",
    "start": "start", "complete": "complete", "fail": "fail", "handoff": "handoff",
    "reopen": "reopen", "issue": "issue", "replan": "replan", "rework": "task-rework",
}


def record_reason(p: Dict[str, Any], d: Deadline, intent: str) -> None:
    """A one-line reason on any acting tool call becomes a decision record."""
    reason = str(p.get("reason") or "").strip()
    if reason:
        engine(["decision", "--reason", reason, "--intent", intent], d)


def t_task(p: Dict[str, Any], d: Deadline) -> Any:
    op = str(p.get("op") or "submit").lower()
    record_reason(p, d, f"task {op} {p.get('id') or ''}".strip())
    command = TASK_OPS.get(op)
    if command is None:
        raise ValueError(f"op must be one of {sorted(TASK_OPS)}")
    args = [command]
    if p.get("id") and op not in ("create", "submit", "reopen", "issue"):
        args += ["--id", str(p["id"])]
    payload = p.get("payload")
    path = p.get("file")
    if payload is not None and not path:
        body = payload if isinstance(payload, str) else json.dumps(payload, indent=1)
        path = spill(f"task-{op}", body)
    if path:
        args += ["--file", str(path)]
    if op == "rework" and str(p.get("note") or "").strip():
        args += ["--note", str(p["note"]).strip()]
    return engine(args + as_args(p.get("args")), d)


def t_advance(p: Dict[str, Any], d: Deadline) -> Any:
    reason = str(p.get("reason") or p.get("note") or "")
    phase = str(p.get("phase") or "").strip()
    args = ["transition", phase, "--reason", reason] if phase else ["advance", "--reason", reason]
    return engine(args, d)


def t_job(p: Dict[str, Any], d: Deadline) -> Any:
    root = project_root()
    job_id = str(p.get("id") or p.get("job_id") or "").strip()
    if not job_id:
        return {"jobs": jobs.listing(root, limit=as_int(p.get("limit"), 10))}
    if p.get("cancel"):
        return jobs.cancel(root, job_id)
    wait_s = min(float(as_int(p.get("wait_s"), 15)), max(d.left(), 1.0))
    state = jobs.wait(root, job_id, wait_s, tail=0)
    if state.get("state") == "done" and state.get("kind") == "engine":
        return {"job_id": job_id, "exit": state.get("exit"), "result": job_result(root, job_id, state)}
    state.pop("dir", None)
    if state.get("state") != "running":
        full = jobs.status(root, job_id, tail=2500)
        state["stdout"], state["stderr"] = full.get("stdout", ""), full.get("stderr", "")
    return state


def t_cli(p: Dict[str, Any], d: Deadline) -> Any:
    args = as_args(p.get("args", p.get("command")))
    if not args:
        raise ValueError("args: the compiler_agent command and its flags, e.g. [\"gates\"]")
    if args[:2] == ["python3", "-m"] or args[:1] == ["compiler_agent"]:
        args = args[3:] if args[:2] == ["python3", "-m"] else args[1:]
    return engine(args, d)


def schema(props: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "additionalProperties": True}


S, L = {"type": "string"}, {"type": ["array", "string"], "items": {"type": "string"}}

TOOLS: List[Tuple[str, str, Dict[str, Any], Callable[[Dict[str, Any], Deadline], Any]]] = [
    ("workflow_status",
     "The brief: next action, parallel work, judgment points, open loops "
     "(attempts, jobs, merges), recent decisions, budgets. Start every turn here. "
     "full=true returns the whole status.",
     schema({"full": {"type": "boolean"}}), t_status),
    ("workflow_dispatch",
     "Start work and get Agent-call directives. kind=task (default; ids or the "
     "next ready task, n<=3), review, debug (ids=[task]), audit (trigger). "
     "Call the Agent tool with each agent_call exactly as returned.",
     schema({"kind": S, "ids": L, "n": {"type": ["integer", "string"]}, "trigger": S,
             "hint": S, "reason": S, "args": L}), t_dispatch),
    ("workflow_task",
     "Create or change tasks: op=submit (file or payload: a task batch JSON), "
     "create, amend, start, complete, fail, handoff, reopen, issue, replan, "
     "rework (id + note: send a task back for a defect found in its code, contract "
     "unchanged - use it instead of adding a task before the first full scan); "
     "extra CLI flags in args.",
     schema({"op": S, "id": S, "file": S, "payload": {}, "args": L, "reason": S, "note": S}), t_task),
    ("workflow_advance",
     "Advance one phase, or move to `phase`. Gate failures are returned as "
     "the list of unmet requirements. Put a one-line reason in `reason`.",
     schema({"phase": S, "reason": S}), t_advance),
    ("workflow_job",
     "Poll a background job (id, waits up to 20 s) or list recent jobs (no id). "
     "cancel=true stops it.",
     schema({"id": S, "wait_s": {"type": ["integer", "string"]}, "cancel": {"type": "boolean"}}),
     t_job),
    ("workflow_cli",
     "Run any other compiler_agent command (args, e.g. [\"gates\"], "
     "[\"fact\", \"--statement\", ...]). See skills/workflow-manager/references/cli.md.",
     schema({"args": L}), t_cli),
]

TOOL_NAMES = [t[0] for t in TOOLS]


def tool_list() -> List[Dict[str, Any]]:
    return [{"name": n, "description": desc, "inputSchema": sch} for n, desc, sch, _ in TOOLS]


def call_tool(name: str, arguments: Dict[str, Any]) -> Tuple[str, bool]:
    entry = next((t for t in TOOLS if t[0] == name), None)
    if entry is None:
        return f"unknown tool: {name}; tools: {', '.join(TOOL_NAMES)}", True
    if os.environ.get("COMPILER_WORKFLOW_SESSION", "").strip().lower() == "optimize":
        # These tools act as the run's manager; an optimization session
        # running beside the run must not move it.
        return ("refused: this is a /workflow-optimize session, not the workflow manager. "
                "Use the opt-* CLI commands (skills/operator-optimization/SKILL.md)."), True
    _, _, sch, fn = entry
    if not isinstance(arguments, dict):
        arguments = {"args": arguments}
    ignored = sorted(k for k in arguments if k not in sch["properties"])
    try:
        result = fn(arguments, Deadline())
    except Exception as exc:  # noqa: BLE001 - engine failure -> tool error
        return str(exc), True
    if ignored and isinstance(result, dict):
        result = dict(result, ignored_arguments=ignored)
    text = bounded(name, result, cap=OUTPUT_CAP * (3 if name == "workflow_dispatch" else 1))
    if ignored and not isinstance(result, dict):
        text += f"\n[ignored arguments: {', '.join(ignored)}]"
    return text, False


# ---------------------------------------------------------------------------
# newline-delimited JSON-RPC 2.0 over stdio
# ---------------------------------------------------------------------------

def handle(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if msg_id is None:            # notifications (initialized, cancelled, ...)
        return None
    try:
        if method == "initialize":
            result: Any = {"protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                           "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tool_list()}
        elif method == "resources/list":
            result = {"resources": []}
        elif method == "prompts/list":
            result = {"prompts": []}
        elif method == "tools/call":
            text, is_error = call_tool(str(params.get("name")), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}]}
            if is_error:
                result["isError"] = True
        else:
            return {"jsonrpc": "2.0", "id": msg_id,
                    "error": {"code": -32601, "message": f"method not found: {method}"}}
    except Exception as exc:  # noqa: BLE001
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32603, "message": str(exc)}}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or "method" not in msg:
            continue
        reply = handle(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
