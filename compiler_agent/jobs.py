"""Detached background jobs with bounded waits (standard library only).

Why: zcode cancels an MCP tool call after 30 seconds and kills a worker whose
single tool call blocks for ~600 seconds without output.  Anything that may run
longer than a few seconds — an attack check against the private broker, an
acceptance run, a regression scan, ``architecture-check --run`` — therefore
runs as a job: started in its own session, recorded on disk, and waited on in
short bounded slices.  The caller gets the result when it finishes in time, or
a job id it can poll; the job itself is never tied to the caller's lifetime.

Layout (project-local, git-ignored):

    .workflow/jobs/<job-id>/meta.json    argv, cwd, kind, started, pid, timeout
    .workflow/jobs/<job-id>/stdout       captured output
    .workflow/jobs/<job-id>/stderr
    .workflow/jobs/<job-id>/exit.json    {"exit": int|null, "finished": iso, "seconds": float}

``exit.json`` is written by the job's own runner process (``python3 -m
compiler_agent.jobs run <dir>``), so completion does not depend on whoever
started the job still being alive.  A job whose runner died without writing
``exit.json`` is reported as ``lost``.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence

RUNTIME_DIRNAME = ".workflow"
JOBS_DIRNAME = "jobs"
DEFAULT_TIMEOUT_S = 6 * 3600
#: Longest single wait slice.  Kept well under zcode's 30 s MCP cancellation
#: and its ~600 s worker inactivity kill.
MAX_WAIT_S = 20.0
TAIL_CHARS = 4000


def jobs_dir(root: Path | str) -> Path:
    return Path(root) / RUNTIME_DIRNAME / JOBS_DIRNAME


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)


def _read_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def start(root: Path | str, argv: Sequence[str], *, kind: str = "command",
          cwd: Optional[Path | str] = None, env: Optional[Mapping[str, str]] = None,
          timeout_s: int = DEFAULT_TIMEOUT_S, label: str = "") -> str:
    """Start ``argv`` as a detached job and return its id immediately."""
    job_id = time.strftime("J%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    directory = jobs_dir(root) / job_id
    directory.mkdir(parents=True, exist_ok=True)
    meta = {"id": job_id, "kind": kind, "label": label, "argv": list(argv),
            "cwd": str(cwd or root), "started": _now(), "started_ts": time.time(),
            "timeout_s": int(timeout_s), "pid": None}
    _write_json(directory / "meta.json", meta)
    run_env = dict(os.environ if env is None else env)
    package_root = str(Path(__file__).resolve().parents[1])
    run_env["PYTHONPATH"] = os.pathsep.join(
        p for p in (package_root, run_env.get("PYTHONPATH", "")) if p)
    proc = subprocess.Popen(
        [sys.executable, "-m", "compiler_agent.jobs", "run", str(directory)],
        cwd=str(cwd or root), env=run_env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)
    meta["pid"] = proc.pid
    _write_json(directory / "meta.json", meta)
    return job_id


def _alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        return False
    # A finished child of this process stays a zombie until reaped.
    try:
        done, _ = os.waitpid(int(pid), os.WNOHANG)
        return done == 0
    except ChildProcessError:
        return True


def _tail(path: Path, limit: int = TAIL_CHARS) -> str:
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return ("…" if size > limit else "") + text


def status(root: Path | str, job_id: str, *, tail: int = TAIL_CHARS) -> Dict[str, object]:
    directory = jobs_dir(root) / job_id
    meta = _read_json(directory / "meta.json")
    if meta is None:
        return {"id": job_id, "state": "unknown"}
    done = _read_json(directory / "exit.json")
    elapsed = round(time.time() - float(meta.get("started_ts") or time.time()), 1)
    out: Dict[str, object] = {"id": job_id, "kind": meta.get("kind"), "label": meta.get("label", ""),
                              "argv": meta.get("argv"), "started": meta.get("started")}
    if done is not None:
        out.update(state="done", exit=done.get("exit"), seconds=done.get("seconds"),
                   finished=done.get("finished"))
    elif _alive(meta.get("pid")):
        out.update(state="running", elapsed_s=elapsed)
    else:
        out.update(state="lost", elapsed_s=elapsed,
                   note="the job runner ended without recording an exit (killed or host restart)")
    if tail:
        out["stdout"] = _tail(directory / "stdout", tail)
        err = _tail(directory / "stderr", min(tail, 1500))
        if err.strip():
            out["stderr"] = err
    out["dir"] = str(directory)
    return out


def wait(root: Path | str, job_id: str, timeout_s: float = MAX_WAIT_S, *,
         tail: int = TAIL_CHARS) -> Dict[str, object]:
    """Wait at most ``timeout_s`` (capped at MAX_WAIT_S) and report the job's state."""
    deadline = time.monotonic() + max(0.0, min(float(timeout_s), MAX_WAIT_S))
    exit_path = jobs_dir(root) / job_id / "exit.json"
    delay = 0.05
    while time.monotonic() < deadline and not exit_path.exists():
        time.sleep(delay)
        delay = min(delay * 1.5, 0.5)
    return status(root, job_id, tail=tail)


def stdout(root: Path | str, job_id: str) -> str:
    try:
        return (jobs_dir(root) / job_id / "stdout").read_text(errors="replace")
    except OSError:
        return ""


def listing(root: Path | str, *, active_only: bool = False, limit: int = 20) -> List[Dict[str, object]]:
    base = jobs_dir(root)
    if not base.is_dir():
        return []
    rows = []
    for directory in sorted(base.iterdir(), reverse=True):
        if not (directory / "meta.json").is_file():
            continue
        row = status(root, directory.name, tail=0)
        row.pop("dir", None)
        if active_only and row.get("state") != "running":
            continue
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def cancel(root: Path | str, job_id: str) -> Dict[str, object]:
    meta = _read_json(jobs_dir(root) / job_id / "meta.json") or {}
    pid = meta.get("pid")
    if pid and _alive(pid):
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except OSError:
            pass
    return status(root, job_id, tail=0)


def _run(directory: Path) -> int:
    """Runner body: execute the recorded argv and always write exit.json."""
    meta = _read_json(directory / "meta.json") or {}
    t0 = time.monotonic()
    code: Optional[int] = None
    try:
        with (directory / "stdout").open("wb") as out, (directory / "stderr").open("wb") as err:
            proc = subprocess.Popen(meta["argv"], cwd=meta.get("cwd") or None,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=err)
            try:
                code = proc.wait(timeout=int(meta.get("timeout_s") or DEFAULT_TIMEOUT_S))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                err.write(f"\njob timed out after {meta.get('timeout_s')}s\n".encode())
                code = None
    except Exception as exc:  # noqa: BLE001 - the runner must always record an exit
        with (directory / "stderr").open("ab") as err:
            err.write(f"\njob runner error: {exc}\n".encode())
        code = None
    _write_json(directory / "exit.json", {"exit": code, "finished": _now(),
                                          "seconds": round(time.monotonic() - t0, 1)})
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) == 2 and args[0] == "run":
        return _run(Path(args[1]))
    sys.stderr.write("usage: python -m compiler_agent.jobs run <job-dir>\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
