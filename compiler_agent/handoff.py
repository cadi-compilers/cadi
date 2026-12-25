"""Shared file, report and invocation operations for fresh agent handoffs.

Role-specific validation and task state transitions stay with their owners.
"""
import contextlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

ORPHAN_ERROR = "invocation did not complete (no report was recorded)"
_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def invocation_deadline() -> str:
    """The optional per-invocation deadline, computed from the environment.

    ``COMPILER_INVOCATION_DEADLINE_SECONDS=0`` (the default) disables the bound.
    """
    try:
        seconds = int(os.environ.get("COMPILER_INVOCATION_DEADLINE_SECONDS", "0"))
    except ValueError:
        seconds = 0
    if seconds <= 0:
        return ""
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def deadline_expired(deadline: str, *, now: Optional[str] = None) -> bool:
    """True when a recorded ISO deadline is at or before ``now``.

    A blank deadline never expires (the bound is optional).  A malformed value is
    treated as expired, so a bad clock string cannot silently disable the bound.
    """
    if not deadline:
        return False
    try:
        moment = datetime.fromisoformat(deadline)
    except ValueError:
        return True
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    current = datetime.fromisoformat(now) if now else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current >= moment


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _extract_json(text: str) -> str:
    m = _FENCE.search(text)
    if m:
        return m.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start:end + 1]
    return ""


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---"):
        return text
    lines = text.splitlines()
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[i + 1:])
    return text


def _short(value: str, limit: int) -> str:
    flat = " ".join(str(value or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def append_invocation(path, invocation):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        handle.write(json.dumps(invocation.to_dict()) + "\n")


def read_invocations(path, record_type):
    if not path.exists():
        return []
    merged = {}
    for line in path.read_text().splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        invocation = record_type.from_dict(data)
        if invocation.id:
            merged[invocation.id] = invocation
    return list(merged.values())



def close_orphans(log, error=ORPHAN_ERROR):
    """Close unfinished invocation records; task recovery remains role-specific."""
    from .model import _now
    closed = []
    for inv in log.invocations():
        if inv.finished_at:
            continue
        inv.finished_at = _now()
        if deadline_expired(inv.deadline, now=inv.finished_at):
            inv.terminal_status = "timeout"
            inv.error = inv.error or f"invocation deadline {inv.deadline} passed before a report"
        else:
            inv.terminal_status = "orphan_closed"
            inv.error = inv.error or error
        log.log_invocation(inv)
        closed.append(inv.id)
    return closed
