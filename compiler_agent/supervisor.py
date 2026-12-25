"""Supervision policy: what to do next when a run has stopped.

A single harness invocation works turn by turn but can **settle before the
workflow reaches DONE**, and the harness then tears the session down.  Deciding
what to do next is a *workflow* concern, not a launcher concern: a stop is the
audit agent's job, so any launcher (a host script, a container entrypoint, CI)
should only loop and ask this module which prompt to run, until the workflow is
terminal.

:func:`next_prompt` returns:

- ``terminal``       -- the phase is ``DONE`` or ``BLOCKED``; the launcher stops;
- ``audit-takeover`` -- a previous run stopped before DONE (a stop snapshot
  exists, or the caller says this attempt follows a stop): the prompt tells the
  audit agent to diagnose the stop (the stop audit, ``trigger=stop``), act on
  the report and continue;
- ``kickoff``        -- a fresh or in-progress run: the project's own kickoff
  when it ships one, otherwise the built-in kickoff;
- ``resume``         -- the launcher continues the previous manager session
  instead of opening a new one (``resumed=True``, see :func:`session_policy`):
  the prompt says what happened, followed by the assessment above when it is
  more than the kickoff the session already holds.

The prompt *text* lives here (workflow knowledge), so a host run and a container
run behave identically and the policy is testable.  Nothing here is
target-specific.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

#: Phases after which no launcher should continue the run.
TERMINAL_PHASES = ("DONE", "BLOCKED")

#: A single attempt must be **bounded**, but not by the clock: the default is
#: therefore **no wall-clock cap** (``0``).  A duration cap punishes a long attempt
#: that is working, and a long-horizon run may legitimately stay in one attempt for
#: many hours; what must be caught is an attempt that is *stuck* (no session
#: activity) or *advancing nothing* (no project revision change), which the two
#: rules below do without looking at elapsed time.  Set ``WORKFLOW_ATTEMPT_TIMEOUT``
#: to a positive number to impose a ceiling as well (``0`` keeps it disabled).
ATTEMPT_TIMEOUT_SECONDS = 0

#: Liveness rule: an attempt is killed for being **stuck**, not merely long.  A
#: productive agent keeps writing its session (every model message and tool call)
#: and commits per task, so a long silence means the hang the other rules cannot
#: distinguish from real work -- a 30-minute cap cut two full-corpus runs off
#: mid-probe.  The default is deliberately generous because **a single inference can
#: take a long time to return**: the budget must stay far above the longest
#: plausible model turn (a large context thinking for tens of minutes) and above
#: the longest *bounded* command an attempt may run.  It is also sized above the
#: longest **measured** single delegation: 85.2 minutes across the four recorded
#: runs' 17 delegations (a child working quietly in the tree writes nothing for
#: its whole runtime), which the previous 5400s default cleared by 4.8 minutes
#: only.  ``WORKFLOW_ATTEMPT_STALL`` overrides it; ``0`` disables the rule.
ATTEMPT_STALL_SECONDS = 10800

#: Progress rule: an attempt that is *talking* but not advancing the project is
#: churning.  The revision is the signal (``git rev-parse HEAD``), not the clock: a
#: productive attempt commits per task.  It must exceed the longest *bounded*
#: command (a long measurement leaves the revision untouched while it runs), so it
#: is even more generous than the liveness budget -- and above the longest
#: measured no-commit block, a full planning delegation (85.2 minutes: the
#: engine commits at task-lifecycle boundaries, so the whole delegation is one
#: revision-silent stretch).  ``WORKFLOW_ATTEMPT_PROGRESS`` overrides it; 0
#: disables the rule.
ATTEMPT_PROGRESS_SECONDS = 14400

#: The stop snapshot the engine writes when a run stalls (a prior stop).
def attempt_timeout() -> int:
    """The per-attempt wall-clock budget; **0 (the default) means no cap**.

    A long-horizon run bounds an attempt by the liveness stall and the progress
    rule instead, so an attempt that keeps advancing the project is never cut for
    taking long.  A positive ``WORKFLOW_ATTEMPT_TIMEOUT`` imposes a ceiling as well;
    anything non-positive (or unparseable) keeps the cap disabled.
    """
    raw = os.environ.get("WORKFLOW_ATTEMPT_TIMEOUT", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return ATTEMPT_TIMEOUT_SECONDS
    return value if value > 0 else 0


def timeout_reason(seconds: int) -> str:
    """Why an attempt was killed at the hard cap (the launcher records this)."""
    if int(seconds) <= 0:
        return ("no wall-clock cap is set (the default): the attempt is bounded by the "
                "liveness stall and the progress rule, so long work is not cut for "
                "taking long (set WORKFLOW_ATTEMPT_TIMEOUT to add a ceiling)")
    return (f"the attempt exceeded its {int(seconds)}s hard cap without finishing: "
            "no attempt may run unbounded (a hung command freezes the run and is "
            "invisible to the no-progress guard)")


def attempt_stall() -> int:
    """The per-attempt liveness budget (seconds without any session activity).

    ``0`` disables the rule; the default is generous because one inference (a long
    thinking turn over a large context) may legitimately write nothing for a while.
    """
    raw = os.environ.get("WORKFLOW_ATTEMPT_STALL", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return ATTEMPT_STALL_SECONDS
    return value if value >= 0 else ATTEMPT_STALL_SECONDS


def attempt_progress() -> int:
    """The per-attempt progress budget (seconds without a project revision change).

    ``0`` disables the rule.
    """
    raw = os.environ.get("WORKFLOW_ATTEMPT_PROGRESS", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return ATTEMPT_PROGRESS_SECONDS
    return value if value >= 0 else ATTEMPT_PROGRESS_SECONDS


def progress_reason(seconds: int) -> str:
    """Why an attempt was killed for not advancing the project."""
    return (f"no project revision change for {int(seconds)}s: the attempt was active "
            "but made no progress (commit a milestone, or record why it cannot). "
            "The budget is sized above the longest measured delegation "
            "(85 min), which lands no commit for its whole runtime")


def stall_reason(seconds: int) -> str:
    """Why an attempt was killed for being stuck (the launcher records this)."""
    return (f"no session activity for {int(seconds)}s: the attempt was stuck (a tool "
            "call that does not return is a failure to record, not a reason to "
            "wait). The budget is sized above the longest measured single "
            "delegation, ~85 minutes of quiet child work")


#: Where a launcher records one finished attempt: ``attempt-N.json`` (the
#: headless harness run's final JSON) and ``attempt-N.err`` (its stderr).  The
#: attempt number comes from the launcher, so classification never has to guess
#: which recording is "newest" (B26).
ATTEMPTS_DIRNAME = ".zcode-attempts"

#: Exit statuses a signal death leaves behind (``128 + signal``): the watchdog's
#: TERM/KILL or the OS, never the provider.
_KILLED_EXIT_CODES = (137, 143)


def _newest_attempt_number(directory: Path) -> Optional[int]:
    """The highest ``attempt-N`` number in the recordings directory."""
    best: Optional[int] = None
    try:
        paths = list(directory.glob("attempt-*.json"))
    except OSError:
        return None
    for path in paths:
        match = re.match(r"^attempt-(\d+)\.json$", path.name)
        if match:
            number = int(match.group(1))
            if best is None or number > best:
                best = number
    return best


def _attempt_tail(path: Path, limit: int = 1000) -> str:
    """The last non-empty stretch of a recording, for the error field."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return ""
    return text.strip()[-limit:]


def classify_attempt(root: Path | str, *, attempt: Optional[int] = None,
                     exit_code: Optional[int] = None,
                     killed: bool = False) -> Dict[str, object]:
    """Classify a finished attempt from what the launcher recorded.

    A model-provider error means the attempt never produced its final answer,
    so a launcher must not count it against the no-progress budget (an
    overloaded provider once burned the whole stall budget and wrote a stop
    snapshot for a workflow that had never been attempted).  The evidence is
    the launcher's own recording -- ``.zcode-attempts/attempt-N.json`` (the
    headless run's final JSON, its answer in ``response``/``result``) and
    ``attempt-N.err`` (its stderr) -- never a harness-internal session log.

    ``attempt`` selects the attempt number; without it the highest-numbered
    recording is used.  ``exit_code`` is the harness process's exit status.
    A watchdog kill (``killed``, or a signal-death exit status) is
    infrastructure, not the provider, and is never a provider failure.
    """
    directory = Path(root) / ATTEMPTS_DIRNAME
    number = attempt if attempt is not None else _newest_attempt_number(directory)
    if number is None:
        return {"provider_failed": False, "error": "",
                "attempt": None, "exit_code": exit_code}
    if exit_code is not None and (exit_code < 0 or exit_code in _KILLED_EXIT_CODES):
        killed = True

    data: Optional[Dict[str, object]] = None
    try:
        loaded = json.loads(
            (directory / f"attempt-{number}.json").read_text(errors="replace"))
    except (OSError, ValueError):
        loaded = None
    if isinstance(loaded, dict):
        data = loaded

    #: A final answer means the model ran and returned; whatever else the
    #: recording holds, the attempt did real work (the revision rule already
    #: protects the no-progress budget for landed work).
    responded = bool(data) and any(
        str(data.get(key) or "").strip() for key in ("response", "result"))
    structured_error = ""
    if data:
        if data.get("is_error"):
            structured_error = str(data.get("error") or data.get("is_error"))
        elif str(data.get("error") or "").strip():
            structured_error = str(data["error"])
    stderr_tail = _attempt_tail(directory / f"attempt-{number}.err")

    provider_failed = (
        not killed
        and (bool(structured_error)
             or (not responded
                 and (exit_code not in (None, 0) or bool(stderr_tail)))))
    return {"provider_failed": provider_failed,
            "error": structured_error or (stderr_tail if provider_failed else ""),
            "attempt": number, "exit_code": exit_code}


def attempt_budget() -> Dict[str, object]:
    """The bounded-attempt policy a launcher reads instead of hardcoding one.

    By default there is **no wall-clock cap** and an attempt is bounded by two
    rules that do not punish long work: a liveness stall (nothing written for this
    long means stuck) and a progress rule (no revision change for this long means
    churning).  Either can be disabled with ``0``; a positive
    ``WORKFLOW_ATTEMPT_TIMEOUT`` adds a wall-clock ceiling.
    """
    seconds = attempt_timeout()
    stall = attempt_stall()
    progress = attempt_progress()
    return {"seconds": seconds, "reason": timeout_reason(seconds),
            "timeout_disabled": int(seconds) <= 0,
            "stall_seconds": stall, "stall_reason": stall_reason(stall),
            "progress_seconds": progress, "progress_reason": progress_reason(progress),
            "env": "WORKFLOW_ATTEMPT_TIMEOUT", "stall_env": "WORKFLOW_ATTEMPT_STALL",
            "progress_env": "WORKFLOW_ATTEMPT_PROGRESS"}


def timed_out_prompt(seconds: int, kill_kind: str = "") -> str:
    """The take-over prompt after an attempt was killed before finishing.

    The kill has three possible causes (the wall-clock cap, a stuck session, or no
    project progress); the prompt names the one the snapshot records and keeps the
    same two demands — bound everything that can run long, and treat a step that
    does not return as a recorded failure.
    """
    causes = {
        "hard": "it exceeded its wall-clock cap",
        "stall": "it was killed by the session-liveness rule (no activity)",
        "progress": "it was killed by the progress rule (no revision change)",
    }
    cause = causes.get(str(kill_kind),
                       "it exceeded its wall-clock cap" if int(seconds) > 0
                       else "it was killed by the liveness or progress rule")
    return (
        f"The previous attempt was **killed before it finished** — {cause}; the "
        "exact reason is the `reason` field of `docs/compiler-agent/STOP_SNAPSHOT.json`.\n"
        "A kill is not a stop the workflow can see, so treat it as one:\n"
        "1. find what it was doing — a command left running (a compile/execute/probe "
        "loop), or a period that advanced nothing — and reproduce it bounded;\n"
        "2. **bound every command that can run long** (`timeout <n> ...`) and make a "
        "step that does not return a **recorded failure**, never an unbounded wait;\n"
        "3. a probe over many cases must print progress per case and be re-runnable "
        "per case, so one bad case cannot consume the whole budget;\n"
        "4. the snapshot lists the **in-flight (uncommitted) changes** it left: land "
        "them (or record why not) before doing anything else — nothing in flight may "
        "be silently lost.\n\n"
        + AUDIT_TAKEOVER
    )


#: The hand-off rule every attempt reads: an attempt boundary is a *new session*,
#: so continuity lives in the repository, and whatever is in flight must be landed
#: (or recorded) before the attempt ends — voluntarily or by budget.
HANDOFF_RULE = """
Hand-off rule (an attempt is a bounded working period, not the whole run):

- **Never end a working period with unlanded work.**  Commit the change, or, when
  it must stay unfinished, record what is in flight and why (a `WIP` commit, or a
  line in `docs/compiler-agent/PROGRESS.md`).  The next attempt starts a **new
  session** and rebuilds everything from the repository, so anything only in this
  conversation is lost.
- State that matters (phase, gates, tasks, facts, measurements, evidence) lives in
  `docs/compiler-agent/` -- never only here.  The launcher may rotate the attempt at
  any budget boundary; that must be a cheap hand-off, not a restart.
- When you end the period **deliberately**, record it with `handoff --id <id>
  --reason ...` (`workflow_task` op `handoff`), **not** `fail`: a
  budget boundary is not a defect, and `fail` consumes the coding-failure and
  debug budgets and feeds the stall counters.
"""


STOP_SNAPSHOT = "STOP_SNAPSHOT.json"

#: Where a launcher records the manager session it opened, so a restart can
#: continue it (``manager-session.json`` under :data:`ATTEMPTS_DIRNAME`).
MANAGER_SESSION_FILE = "manager-session.json"

#: Session policies a launcher may run under (``WORKFLOW_SESSION``):
#:
#: - ``continue`` (default) -- a restart of the launcher (a new container after
#:   an outage, a stop, a host reboot) continues the recorded manager session,
#:   and so does the attempt after a provider failure; an attempt that ends
#:   normally inside one launcher is still followed by a new session, the
#:   hand-off contract every prompt states.
#: - ``always``  -- every attempt continues the recorded session.
#: - ``fresh``   -- every attempt opens a new session (the behaviour before
#:   2026-10-23).
#:
#: Continuing matters because a manager session is the run's working memory
#: between commits: the 10-22 provider outage stopped four runs whose managers
#: held 180K-610K tokens of context, and a new session starts from a stop-audit
#: takeover instead of the work it was doing.
SESSION_POLICIES = ("continue", "always", "fresh")


def session_policy() -> str:
    """``WORKFLOW_SESSION``, or ``continue`` when unset or not a policy."""
    raw = os.environ.get("WORKFLOW_SESSION", "").strip().lower()
    return raw if raw in SESSION_POLICIES else "continue"


#: The prompt a continued manager session receives instead of a kickoff.
RESUMED_SESSION = """This is the same manager session, continued after the run was interrupted (the
launcher was restarted, or the model provider failed).  Your conversation is
intact, but the process that ran it is not: every child agent and background
command you had in flight is gone, and the launcher has reclaimed any task left
RUNNING.  Re-read the workflow status (`compiler_agent status`, or `/workflow`),
then continue where you left off -- re-dispatch reclaimed work through the
normal task protocol, never by assuming a lost child finished it.
"""


def resumed_prompt(decision: Dict[str, object]) -> Dict[str, object]:
    """Turn a decision into the one a continued session receives.

    A terminal decision stays terminal.  The kickoff is dropped (the session
    already holds it); any other assessment -- a stop to audit, a killed
    attempt -- follows the preamble, because it may concern something the
    session never saw.
    """
    if decision.get("terminal"):
        return decision
    inner = str(decision.get("prompt") or "").strip()
    prompt = RESUMED_SESSION
    if (decision.get("kind") != "kickoff" or decision.get("guidance")) and inner:
        prompt += ("\nThe launcher's assessment of this restart follows; act on "
                   "it unless you had already handled what it describes.\n\n"
                   + inner + "\n")
    out = dict(decision)
    out.update({"kind": "resume", "resumed_from": decision.get("kind"),
                "prompt": prompt})
    return out

#: The built-in kickoff, used when the project ships no KICKOFF.md.
DEFAULT_KICKOFF = """\
Build the compiler for the target described by `chip.md`, covering the operators
in `ops/`, by running the compiler-development workflow to completion.

You are the audit agent (manager of the run).  Read `docs/ARCHITECTURE.md`,
`docs/WORKFLOW.md` and `docs/STATE_MODEL.md`; the project is the current
directory.  Work only from `docs/compiler-agent/PROJECT_STATE.json` -- never from
this conversation.  There is no pre-existing implementation: generate everything
from the two inputs.

Follow the state machine: environment analysis -> chip analysis -> workload
analysis -> planning -> plan review -> implementation -> integration ->
optional optimization -> final validation -> DONE. Honor the target input's
`Acceptance scope` and the persisted `acceptance_scope`: `correctness_only`
skips measured performance optimization and finishes on current full comparison
plus required execution evidence. Basic compiler optimizations remain normal
coding/input implementation with legality and result checks. Do not request
timings or performance improvement there.

- The environment is pre-provisioned with the toolchain, runtime and a real
  profiling stack.  Do not install tools, and never claim a tool cannot be
  installed.
- When performance is in scope, optimization must be profile-guided: run a real profiling tool, record its
  command and hotspot output in `OPTIMIZATION_PLAN.md`, and choose
  transformations from that profile.
- The architecture review is independent: delegate its reading to a fresh
  read-only reviewer child where the harness provides one, and record the
  verdict verbatim — never approve your own plan.
- Keep the full scan, failure classification and implementation by class.
- G0-G7 retain PASS. G8 requires current full input execution/comparison,
  including required multi-worker and specialized-instruction evidence. G9
  requires an evidenced performance improvement only for performance scope;
  correctness_only does not require or pretend to pass G9. Additional audit objectives, hidden
  cases and completion audits are advisory and cannot extend the repair loop.
- Missing verification needs testing; missing records need supplementation.
  Neither consumes coding failures or forces debug/replanning.

A failing test, an unsupported feature or a complex operator is work, not a
reason to stop.  Request the structured debug hand-off when stuck, and run the
stop audit (`trigger=stop`) if the run stalls.  Execute tasks through your
harness's task-execution protocol (a fresh delegated worker per attempt where
the harness provides one), and never claim done without executed-and-compared
evidence.
""" + HANDOFF_RULE

#: The audit take-over prompt used after a run stopped before DONE.
AUDIT_TAKEOVER = """\
Continue the compiler-development workflow for the project in the current
directory.  The previous session **stopped before the workflow reached `DONE`**
-- a stop is the audit agent's job to resolve, not a stop condition.

You are the manager of the run. Resume from repository state; the delegated
audit agent provides observations and advice:

1. Read `docs/compiler-agent/PROJECT_STATE.json`, and
   `docs/compiler-agent/STOP_SNAPSHOT.json` / `AUDIT_INPUT.md` if present, to see
   where it stopped and why.  Run `compiler_agent status` (or `/workflow`) to
   see the phase, gates and tasks.
2. Run the stop audit (`trigger=stop`) through the harness's audit delegation
   (in zcode, `/audit-delegate`). Read its observations and the current manager
   guidance. Repeated failures or restarts are evidence, not instructions to
   take over coding, reject replanning or shrink the input set.
3. The manager classifies actual failures and submits concrete case-bound tasks.
   Delegate directly to a coding subagent; diagnosis is optional. Send defective
   implementation plans to the planner and contract changes through review.
4. Continue with `workflow_status` and fresh task workers (in zcode,
   `workflow_dispatch`; each worker files its own report through the CLI). The manager never
   implements the task itself. Preserve completed deliveries and recover ended
   invocations before retrying. Correctness repair allows two rounds with at most
   ten logical tasks each; restarting a worker on the same task consumes no slot.
   Stop on completion, an explicit exhausted repair budget, or an evidenced true
   external blocker. Never claim that stopping proves correctness.

Rules:

- Never claim `DONE` without executed-and-compared evidence on the real target
  (every target operator executed and compared, with the whole declared shape x
  dtype matrix under the original comparison rules).
- A failing case, an unsupported feature or a complex operator is **work**: fix
  it, or raise a design issue and replan -- never skip it and never stop to ask.
- Optimization uses a reproduced measured improvement and current full input
  regression. Additional audit targets and maturity work cannot extend it.
""" + HANDOFF_RULE


def stop_snapshot_path(root: Path | str) -> Path:
    return Path(root) / "docs" / "compiler-agent" / STOP_SNAPSHOT


def stop_snapshot_is_fresh(root: Path | str) -> bool:
    """Return false when a structured stop snapshot no longer matches state."""
    path = stop_snapshot_path(root)
    if not path.exists():
        return False
    try:
        snapshot = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return True  # legacy/invalid snapshots still route to an audit takeover
    from .audit import snapshot_fresh
    return snapshot_fresh(Path(root), snapshot)


#: How many consecutive blocking audit adjudications stop the launcher.  A true
#: external blocker is the audit's terminal verdict; re-running the loop does not
#: change it (one run rotated six identical BLOCKED verdicts until an operator
#: stopped it).  ``WORKFLOW_BLOCKED_ROTATION=0`` disables the rule.
BLOCKED_ROTATION_THRESHOLD = 2


def blocked_rotation_threshold() -> int:
    """The threshold, from ``WORKFLOW_BLOCKED_ROTATION`` (``0`` disables)."""
    try:
        value = int(os.environ.get("WORKFLOW_BLOCKED_ROTATION",
                                   str(BLOCKED_ROTATION_THRESHOLD)))
    except (TypeError, ValueError):
        return BLOCKED_ROTATION_THRESHOLD
    return value if value >= 0 else BLOCKED_ROTATION_THRESHOLD


def _finished_audits(root: Path | str) -> List[Dict[str, object]]:
    """The project's finished audit invocations, oldest first."""
    path = Path(root) / "docs" / "compiler-agent" / "AUDIT_LOG.jsonl"
    if not path.is_file():
        return []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    merged: Dict[str, Dict[str, object]] = {}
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
    finished = [row for row in merged.values() if row.get("finished_at")]
    finished.sort(key=lambda row: str(row.get("finished_at", "")))
    return finished


def _blocking_adjudication(row: Dict[str, object]) -> bool:
    """A true external blocker: the audit's terminal verdict, not a defect."""
    return (str(row.get("recommendation", "")) == "BLOCKED"
            or str(row.get("classification", "")) == "external-blocker")


def _adjudication_signature(row: Dict[str, object]) -> str:
    return f"{row.get('classification', '')}|{row.get('recommendation', '')}"


def blocked_rotation(root: Path | str, *, threshold: Optional[int] = None) -> Dict[str, object]:
    """Detect a trailing run of identical blocking audit adjudications.

    Consecutive *and* identical, so a blocker fixed and later re-encountered does
    not count as a loop; re-running the same audit cannot resolve it.
    """
    limit = blocked_rotation_threshold() if threshold is None else max(0, threshold)
    if limit <= 0:
        return {"blocked": False, "count": 0, "threshold": limit, "signature": ""}
    rows = _finished_audits(root)
    trailing: List[Dict[str, object]] = []
    for row in reversed(rows):
        if not _blocking_adjudication(row):
            break
        trailing.append(row)
    signature = _adjudication_signature(trailing[0]) if trailing else ""
    same = bool(trailing) and all(
        _adjudication_signature(row) == signature for row in trailing)
    if trailing and len(trailing) >= limit and same:
        return {"blocked": True, "count": len(trailing),
                "threshold": limit, "signature": signature}
    return {"blocked": False, "count": len(trailing), "threshold": limit,
            "signature": signature}


def next_prompt(
    *,
    phase: str,
    root: Path | str,
    after_stop: bool = False,
    timed_out: bool = False,
    kill_kind: str = "",
    kickoff_path: Optional[Path | str] = None,
    resumed: bool = False,
) -> Dict[str, object]:
    """The next supervisor decision: terminal, audit-takeover, kickoff or resume."""
    decision = _next_prompt(phase=phase, root=root, after_stop=after_stop,
                            timed_out=timed_out, kill_kind=kill_kind,
                            kickoff_path=kickoff_path)
    from .store import Workspace
    from .manager import guidance
    ws = Workspace(root)
    if ws.exists() and not decision.get("terminal"):
        view = guidance(ws.load(), ws)
        decision["guidance"] = view
        if view.get("terminal"):
            return {"terminal": True, "phase": view["phase"],
                    "kind": "repair-budget-exhausted" if view["action"] == "budget_exhausted" else view["action"],
                    "reason": view["next_action"], "guidance": view, "prompt": ""}
        if decision["kind"] == "kickoff":
            decision["prompt"] = (
                "Continue from the current repository state. Use workflow_status for the "
                "recommended action; after each report or amendment refresh it. "
                "The manager defines concrete repair tasks from evidence; the engine enforces "
                "budget, freshness and acceptance.\n" + HANDOFF_RULE.strip())
        decision["prompt"] += (
            "\nCurrent manager guidance (after any required recovery, refresh before dispatch):\n"
            + json.dumps(view, ensure_ascii=False))
    return resumed_prompt(decision) if resumed else decision


def _next_prompt(
    *,
    phase: str,
    root: Path | str,
    after_stop: bool,
    timed_out: bool,
    kill_kind: str,
    kickoff_path: Optional[Path | str],
) -> Dict[str, object]:
    if phase in TERMINAL_PHASES:
        return {"terminal": True, "phase": phase, "kind": "terminal", "prompt": ""}
    if timed_out:
        # The attempt was killed mid-tool-call: whatever it was doing is unknown,
        # so the audit agent takes over rather than resuming blindly.
        return {"terminal": False, "phase": phase, "kind": "audit-takeover",
                "timed_out": True,
                "prompt": timed_out_prompt(attempt_timeout(), kill_kind)}
    stopped = bool(after_stop) or stop_snapshot_path(root).exists()
    if stopped:
        # A repeated blocking adjudication is independent of the snapshot's
        # freshness: the audit's own bookkeeping changes the state, so checking
        # freshness first would route every blocked rotation back to `regenerate`
        # and never terminate it.
        rotation = blocked_rotation(root)
        if rotation["blocked"]:
            return {"terminal": True, "phase": phase, "kind": "blocked-rotation",
                    "transition": "BLOCKED",
                    "reason": (f"{rotation['count']} consecutive "
                               f"{rotation['signature']} audit adjudications: "
                               "a true external blocker ends the run"),
                    "prompt": ""}
        if not after_stop and not stop_snapshot_is_fresh(root):
            return {"terminal": False, "phase": phase, "kind": "stale-snapshot",
                    "prompt": "The stop snapshot is stale. Regenerate a fresh snapshot "
                              "from the current project state before diagnosing the stop."}
        return {"terminal": False, "phase": phase, "kind": "audit-takeover",
                "prompt": AUDIT_TAKEOVER}
    prompt = DEFAULT_KICKOFF
    if kickoff_path:
        path = Path(kickoff_path)
        if path.exists():
            custom = path.read_text()
            # A project may tailor the kickoff, but it cannot opt out of the
            # repository hand-off contract. Empty/whitespace-only files are
            # treated as absent so they do not erase the built-in workflow
            # instructions.
            if custom.strip():
                prompt = custom.rstrip()
                if "Hand-off rule" not in prompt:
                    prompt += "\n" + HANDOFF_RULE.strip()
    return {"terminal": False, "phase": phase, "kind": "kickoff", "prompt": prompt}


def supervisor_status(*, phase: str, root: Path | str,
                      after_stop: bool = False) -> Dict[str, object]:
    """A compact status for a launcher: is the run terminal, and why?"""
    if phase in TERMINAL_PHASES:
        return {"terminal": True, "phase": phase, "kind": "terminal",
                "reason": f"phase is {phase}"}
    if bool(after_stop) or stop_snapshot_path(root).exists():
        rotation = blocked_rotation(root)
        if rotation["blocked"]:
            return {"terminal": True, "phase": phase, "kind": "blocked-rotation",
                    "reason": (f"{rotation['count']} consecutive "
                               f"{rotation['signature']} audit adjudications")}
        if not after_stop and not stop_snapshot_is_fresh(root):
            return {"terminal": False, "phase": phase, "kind": "stale-snapshot",
                    "reason": "stop snapshot no longer matches current state"}
        return {"terminal": False, "phase": phase, "kind": "audit-takeover",
                "reason": "a previous run stopped before DONE"}
    return {"terminal": False, "phase": phase, "kind": "kickoff",
            "reason": "fresh or in-progress run"}
