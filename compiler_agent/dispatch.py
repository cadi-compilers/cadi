"""The decisions a delegation must not leave to the session.

Every delegation in this workflow — a task attempt, the architecture review,
a debug hand-off, an audit — was decided half by the engine and half by the
session.  The engine built the bundle; the *session* then picked the subagent
profile, concatenated the system prompt with the user prompt, chose
foreground or background, and wrote the call's description.  Those are
decisions, not transport.

This module holds them, so each flow's ``build_dispatch`` assembles a
directive the session passes to the harness **unchanged**.  It deliberately
does not abstract where each flow writes its prompts: a review bundle lives
with the review state and a task bundle with the task inputs, and a shared
directory would only make a stale one harder to attribute.

**What cannot move here.**  The Agent-tool invocation itself.  The engine is
a separate process and that tool exists only inside the model's turn — which
is why ``TaskInvocation.agent_id`` is filled in from the call's *result*
("the engine cannot observe the spawn", :mod:`compiler_agent.model`).  That
is a property of the harness, not a gap to paper over; the directive is
complete precisely so the session has nothing left to decide.  A harness
hook can still *enforce* it: :func:`record_pending_spawn` leaves the call for
one (``zcode/spawn_guard.py``).
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional


def autopilot() -> bool:
    """Is this an unattended run?

    ``COMPILER_WORKFLOW_AUTOPILOT=1`` is the repository's existing signal for
    "no human is present" (AGENTS.md rule 11).
    """
    return str(os.environ.get("COMPILER_WORKFLOW_AUTOPILOT", "")).strip() == "1"


#: The explicit opt-in for yielding in an attended run.  Foreground is the
#: default everywhere; this exists for a harness whose turn budget makes a
#: blocking call impractical.
BACKGROUND_ENV = "COMPILER_WORKFLOW_BACKGROUND"


def run_in_background(unattended: Optional[bool] = None) -> bool:
    """Whether the harness call should yield instead of blocking.

    Foreground by default, in both modes.  Headless (``zcode -p``) is a hard
    constraint: a yielded turn ends the attempt, so the call blocks, and no
    switch can override that.  Attended used to default to background on two
    grounds the measured runs overturned: the per-turn hook was said to
    observe the delegation -- but it fires on user prompts, and none arrive
    while the child runs its 17-85 minutes, so nothing was ever observed;
    and the spawn was said to return the child's identity immediately -- but
    a foreground call returns it too (only later), and a running identity is
    already available through ``invocation-heartbeat``.  What background
    actually bought was the one dispatch parameter the engine had priced
    nowhere: how long to wait.  The manager guessed -- a recorded run slept
    570 seconds and treated a wait timeout as an event (see
    :func:`wait_policy`).  Foreground makes the wait exactly the child's
    runtime, with zero extra turns and zero guessing.  An attended run opts
    back into yielding with ``COMPILER_WORKFLOW_BACKGROUND=1``.
    """
    unattended = autopilot() if unattended is None else bool(unattended)
    if unattended:
        return False
    return str(os.environ.get(BACKGROUND_ENV, "")).strip() == "1"


# ---------------------------------------------------------------------------
# the wait, priced by the engine
# ---------------------------------------------------------------------------

#: Re-check interval for a delegation that runs in the background.  Coarse on
#: purpose: each check is a turn the manager spends on nothing.
WAIT_INTERVAL_S = 600
#: The longest single blocking wait call (TaskOutput block=true, a sleep, a job
#: wait).  Six recorded attempts died with a 600 s TaskOutput block: the
#: harness kills a session whose one tool call stays silent for 600 s.
MAX_SINGLE_WAIT_S = 240

#: The built-in first-check floor when a project has no measured history of
#: its own: no delegation across the four recorded runs finished inside 15
#: minutes, so anything earlier is a guaranteed empty check.  Analysis and
#: planning delegations measured 17-50 minutes; the first implementation
#: task 23.5+.
DEFAULT_FIRST_CHECK_S = 1200
_FIRST_CHECK_FLOOR_S = {"analysis": 1200, "planning": 1200}

#: Below this many finished samples a percentile is noise, not statistics.
MIN_SAMPLES = 3


def _percentile(values: List[float], q: float) -> float:
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1))
    return ordered[rank]


def _delegation_durations(root: Path | str, capability: str) -> List[float]:
    """Finished delegation durations (seconds) for one capability.

    Read from the project's own ledger
    (``docs/compiler-agent/TASK_INVOCATIONS.jsonl``): the durations of every
    finished invocation whose task declared ``capability`` (joined through
    ``PROJECT_STATE.json``).  This is data the engine already records; the
    wait is priced from it instead of being guessed.
    """
    if not capability:
        return []
    base = Path(root) / "docs" / "compiler-agent"
    try:
        state = json.loads((base / "PROJECT_STATE.json").read_text())
        cap_of = {str(t.get("id")): str(t.get("capability") or "")
                  for t in (state.get("tasks") or [])}
    except (OSError, ValueError):
        return []
    ledger = base / "TASK_INVOCATIONS.jsonl"
    try:
        lines = ledger.read_text().splitlines()
    except OSError:
        return []
    # The ledger is append-only and one invocation may span several rows (a
    # start, heartbeats, the finish): merge by id, last row wins, exactly
    # like TaskLog.invocations -- or the same delegation is counted once per
    # row and the percentiles answer to write frequency, not duration.
    merged: Dict[str, dict] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("id"):
            merged[str(row["id"])] = row
    out: List[float] = []
    for row in merged.values():
        if not row.get("finished_at"):
            continue
        if cap_of.get(str(row.get("task_id"))) != capability:
            continue
        try:
            started = datetime.fromisoformat(str(row["started_at"]))
            finished = datetime.fromisoformat(str(row["finished_at"]))
        except (KeyError, ValueError):
            continue
        seconds = (finished - started).total_seconds()
        if seconds > 0:
            out.append(seconds)
    return out


def wait_policy(root: Path | str, capability: str = "") -> Dict[str, object]:
    """The engine-priced wait for a delegation that runs in the background.

    "How long to wait" used to be the one dispatch parameter the engine left
    to the manager to guess -- profile, prompt, description and background
    were all engine-decided, and the wait was not.  The manager guessed 570
    seconds and then treated the wait primitive's timeout as an event.  The
    policy prices the wait from the project's own history: first check at
    ``max(p50, 600s)``, re-check every 600s, give up after ``3 x p90``.  With
    fewer than three finished samples the built-in floor stands in
    (analysis/planning start checks at 20 minutes; the floor for anything
    unmeasured is the same).  ``on_wait_timeout`` states the rule the wait
    discipline tests pin: a timeout is not an event.
    """
    durations = _delegation_durations(root, capability)
    if len(durations) >= MIN_SAMPLES:
        p50 = _percentile(durations, 0.5)
        p90 = _percentile(durations, 0.9)
    else:
        p50 = _FIRST_CHECK_FLOOR_S.get(capability, DEFAULT_FIRST_CHECK_S)
        p90 = 2 * p50
    return {
        "first_check_after_s": int(max(p50, WAIT_INTERVAL_S)),
        "interval_s": WAIT_INTERVAL_S,
        "give_up_after_s": int(3 * p90),
        "max_single_wait_s": MAX_SINGLE_WAIT_S,
        "on_wait_timeout": ("the child is still running; a wait timeout is "
                            "not an event -- re-enter the wait (each wait call at most "
                            f"{MAX_SINGLE_WAIT_S} s)"),
    }


def relative(root: Path | str, path: Path | str) -> str:
    """A project-relative path, for a child that reads it with a shell."""
    base = Path(root)
    try:
        return str(Path(path).relative_to(base))
    except ValueError:                          # pragma: no cover - same tree
        return str(path)


def bootstrap(*, who: str, system_rel: str, prompt_rel: str,
              reads: str, file_with: str, reply_with: str,
              extra: str = "") -> str:
    """The child's whole prompt: two paths and what to do with them.

    Fixed length by construction.  The contract the child reads is on disk,
    so the manager's context carries a pointer instead of the bundle — and
    the child's context carries the bundle itself instead of a summary of it.
    """
    lines = [
        f"{who} Your entire context is two files in this repository:",
        f"  - `{system_rel}` — how to work: your role contract, the procedure "
        "and the output contract.",
        f"  - `{prompt_rel}` — what to do: {reads}.",
        "Read both before anything else. Nothing else is known to you, and "
        "nothing else is needed; no conversation content applies.",
        "",
        "When you are done, file your own result with the engine:",
        f"  `{file_with}`",
    ]
    if extra:
        lines += ["", extra]
    lines += [
        "",
        "Then reply with ONE line and nothing more:",
        f"  `{reply_with}`",
    ]
    return "\n".join(lines)


def agent_call(*, subagent_type: str, description: str, prompt: str,
               unattended: Optional[bool] = None) -> Dict[str, object]:
    """The four parameters of the harness call, all engine-decided."""
    return {
        "subagent_type": subagent_type,
        "description": description,
        "run_in_background": run_in_background(unattended),
        "prompt": prompt,
    }


# ---------------------------------------------------------------------------
# the spawn, handed to the harness hook
# ---------------------------------------------------------------------------

#: The latest directive's Agent call, for a harness hook to enforce.
PENDING_SPAWN_FILE = "PENDING_SPAWN.json"


def record_pending_spawn(state_dir: Path | str, *, channel: str, ref: str,
                         call: Dict[str, object], role: str = "") -> Path:
    """Leave the directive's Agent call where a pre-tool hook can read it.

    The engine still cannot make the call, but a harness whose pre-tool hook
    may replace a tool's input (zcode's ``PreToolUse`` ``updatedInput``) can
    make the session's call *be* this one: the hook substitutes the recorded
    call and marks it consumed, so a paraphrased prompt or a different profile
    never reaches the child.  The latest directive wins -- a re-dispatch
    supersedes an unspent one, exactly as it supersedes it in the manager's
    hands.  Without such a hook the file is inert and the session remains the
    transport this module's docstring describes.

    ``role`` is the role contract the child works under (``agents/<role>.md``),
    so a harness that registers the roles as its own subagents can run the
    child as that role instead of the generic profile in ``call``.
    """
    path = Path(state_dir) / PENDING_SPAWN_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "channel": channel,
        "ref": ref,
        "role": role,
        "agent_call": call,
        "written_at": datetime.now().isoformat(timespec="seconds"),
        "consumed_at": None,
    }
    # Several directives can be pending at once (parallel dispatch): keep a
    # queue of unspent ones, and the latest at the top level as before.
    queue = []
    try:
        previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        queue = [r for r in previous.get("queue", []) if isinstance(r, dict)]
        if not queue and isinstance(previous.get("agent_call"), dict):
            queue = [{k: v for k, v in previous.items() if k != "queue"}]
    except (OSError, ValueError, AttributeError):
        queue = []
    queue = [r for r in queue if not r.get("consumed_at") and r.get("ref") != ref][-8:]
    queue.append(dict(record))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(dict(record, queue=queue), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path
