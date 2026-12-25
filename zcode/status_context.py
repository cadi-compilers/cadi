#!/usr/bin/env python3
"""UserPromptSubmit hook: inject the authoritative workflow state into the
conversation before each turn (context reconstruction).

Output: one strict-schema JSON object ``{"additionalContext": "..."}`` on
stdout (empty output when there is no state, which is also valid).

Also registered for ``SessionStart`` (matcher ``compact``): after a
``/compact`` the same overlay rebuilds the manager's context from the
repository instead of from the summary.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from hook_common import (load_brief, load_opt_brief, open_delegation, optimize_session,
                         project_root, read_payload, workflow_home)

#: The auditor contract arrives whole.  At the previous 1,200 characters it
#: was cut mid-sentence inside the execution-boundary statement, so the
#: manager never received the part that says it does not execute tasks.
AUDITOR_LIMIT = 16000

AUDITOR_FALLBACK = """### You are the audit agent (manager of the run)

You own the run, not one task — and you never execute a task yourself. Every
task attempt is delegated through workflow_dispatch (→ a FRESH general-purpose
child whose only context is the engine-built bundle; the child files its own
report through the CLI); you never edit compiler files, apply patches or commit.
A task with a worker in flight can only be changed through its report. The
architecture review is delegated too (/review-delegate: a fresh read-only
reviewer child; its verdict is recorded verbatim) — you never approve your
own plan. Use the current manager guidance for work selection, evidence,
acceptance and budget; preserve deliveries and original comparison policies."""


def read_limited(path: Path, limit: int = 1200) -> str:
    """The file's body, without its frontmatter.

    The role contracts are also zcode subagent definitions, and their
    frontmatter (``disallowedTools`` on the read-only audit child) describes
    that child, not the manager reading the same contract here.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    if text.startswith("---\n") and "\n---\n" in text[4:]:
        text = text[4:].split("\n---\n", 1)[1].lstrip("\n")
    return text[:limit]


OPT_CONTEXT = """## Operator optimization session (/workflow-optimize)
You are optimizing ONE corpus operator in a session of your own, beside the
workflow run — you are not its manager. Never call the workflow_* MCP tools or
manager CLI commands, and never edit the main project tree: work only in the
campaign's worktree, through the `opt-*` CLI commands, following
skills/operator-optimization/SKILL.md."""


def optimization_context(root: Path) -> str:
    brief = load_opt_brief(root)
    return OPT_CONTEXT + "\n\n" + (brief or "No campaign is open yet: run opt-start --op <operator>.")


def main() -> int:
    payload = read_payload()
    root = project_root(payload)
    if optimize_session(root, payload, mark=True):
        print(json.dumps({"additionalContext": optimization_context(root)}))
        return 0
    state_path = root / "docs" / "compiler-agent" / "PROJECT_STATE.json"
    if not state_path.is_file():
        context = [
            "## Compiler-development workflow",
            "No workflow state found in this repository.",
            "If the user wants to start a new compiler project, call "
            "workflow_init first (inputs are always a target description and "
            "an operator corpus).",
        ]
        print(json.dumps({"additionalContext": "\n".join(context)}))
        return 0
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("state must be an object")
    except (OSError, ValueError):
        print(json.dumps({"additionalContext":
                          "## Compiler-development workflow\n"
                          "PROJECT_STATE.json is unreadable; inspect it before "
                          "acting."}))
        return 0

    home = workflow_home()
    lines = [
        "## Compiler-development workflow",
        f"Project: {state.get('project') or '(unnamed)'}",
    ]
    try:
        # The brief, not the whole guidance: after a compaction this is the
        # manager's memory of what is in flight and what it already decided.
        brief = load_brief(root)
        lines += ["Current state (read-only brief; workflow_status returns the same):",
                  brief["text"]]
    except Exception:
        lines.append("Manager guidance is unavailable; call workflow_status and resolve its error before acting.")

    # The auditor contract is 11,590 characters and the default 1,200-char
    # bound cut it **mid-sentence** at "It does not execute task" -- the one
    # sentence that states the execution boundary -- and dropped `##
    # Procedure`, `## Rules`, `## Output contract` and `## Continuity and
    # memory` entirely.  The manager's whole job description was being
    # truncated out of its own overlay.  The contract is the authoritative
    # statement of what the manager may and may not do; it arrives whole.
    auditor = read_limited(home / "agents" / "auditor.md", limit=AUDITOR_LIMIT)
    if not auditor:
        auditor = (Path(os.environ.get("COMPILER_WORKFLOW_HOME", ""))
                   / "agents" / "auditor.md")
        auditor = (read_limited(auditor, limit=AUDITOR_LIMIT)
                   if str(auditor) else "")
    lines += ["", "### You are the audit agent (manager of the run)",
              (auditor or AUDITOR_FALLBACK).strip()]
    # The manager does not wear the task's role contract: a RUNNING task
    # means a delegated worker is executing it, and the child files its own
    # report (see the in-flight card below).
    delegation = open_delegation(root)
    if delegation:
        lines += ["",
                  f"Delegated task in flight: {delegation.get('task_id')} "
                  f"(attempt {delegation.get('attempt')}, invocation "
                  f"{delegation.get('id')}). The child files its own report, "
                  "so wait: dispatch another task only when workflow_status lists it under `parallel`, do not mark the run "
                  "finished, and do not poll. A wait that returns a timeout "
                  "is not an event — the child is still running; re-enter the "
                  "wait. When it returns, read what the "
                  "engine recorded. Only if the child died without filing "
                  "anything do you file a FAILED report for it "
                  "(`workflow_cli` task-report --file ...) carrying the error "
                  "— never a fabricated success."]
    # A hook cannot mutate the agent's shell, so the project's declared
    # environment is not sourced per turn.  The worker's own bundle carries
    # this instruction (`_environment_instructions`), which is where it
    # belongs: the manager runs no build or measurement commands.  It stays
    # here only so the manager can tell a worker's environment failure from a
    # missing tool.
    if (root / ".env").is_file():
        lines += [
        "",
        "This project declares a `.env`; every delegated worker's bundle "
        "carries the instruction to source it. You run no build or "
        "measurement commands yourself — if a worker reports a missing tool, "
        "that is an environment fact to record, not a command for you to run.",
    ]
    print(json.dumps({"additionalContext": "\n".join(lines)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
