#!/usr/bin/env python3
"""PreToolUse hook (matcher ``Agent|Task``): the spawn is the engine's.

Every delegation's directive is decided by the engine
(``compiler_agent/dispatch.py``), but the Agent-tool call itself happens in
the manager's turn, so the manager used to be trusted to pass the directive
through unchanged.  The engine now also leaves the directive's call in
``docs/compiler-agent/PENDING_SPAWN.json``; this hook makes the session's
call *be* that one:

- no workflow state            -> no opinion (not a workflow project);
- no PENDING_SPAWN.json at all -> no opinion: the engine predates the
                                  record (the plugin is user-wide, so it also
                                  meets projects run by an older engine);
                                  once written the file stays, spent or not;
- an unspent pending directive -> allow, with ``updatedInput`` set to the
                                  recorded call, and mark it spent;
- nothing pending              -> deny: a spawn is only ever the product of a
                                  ``workflow_*_dispatch``.

When the directive names the child's role, the child runs as the plugin's
native subagent for it -- the role contract ``agents/<role>.md`` itself,
which zcode registers from the plugin's ``agents/`` directory as
``<plugin>:<role>`` -- provided its read-only-ness (a ``tools`` allowlist in the
frontmatter allowlist without a writing tool) matches the engine's profile
(``Explore`` is read-only), so a
writable task attempt is never squeezed into a read-only role or the reverse.

A child cannot spawn a child in zcode, so every Agent call that reaches this
hook is the manager's.  ``WORKFLOW_SPAWN_GUARD=off`` disables the hook.
"""

from __future__ import annotations

import json
import os
import re
import sys

from hook_common import (HERE, emit, enabled, load_state, log_event, now,
                         optimize_session, project_root, read_payload, state_dir)

PENDING_FILE = "PENDING_SPAWN.json"

#: Every zcode tool that writes a file.
WRITE_TOOLS = ("Write", "Edit", "ApplyPatch")
EXEMPT_PHASES = ("DONE",)

DENY_REASON = (
    "No engine directive is pending. Use workflow_dispatch (kind task, review, "
    "debug or audit); a directive is spent once. If a spawn failed or "
    "was cancelled, do not redispatch while its invocation is open. Wait for a "
    "live worker, or cancel it and confirm exit. After confirming affected "
    "executions ended, use reconcile-running --force or close-invocations, then "
    "dispatch again. Launch failures and interruptions are infrastructure loss, "
    "not implementation failures; do not charge the coding-failure budget.")


def choose(pending: dict, original: dict):
    """The unspent directive this Agent call is for.

    With parallel dispatch several directives are pending: prefer the one whose
    invocation id or description the session's call carries, else the oldest.
    """
    queue = pending.get("queue")
    if not isinstance(queue, list) or not queue:
        queue = [pending]
    live = [r for r in queue if isinstance(r, dict) and not r.get("consumed_at")
            and isinstance(r.get("agent_call"), dict)]
    if not live:
        return None
    said = " ".join(str(original.get(k, "")) for k in ("prompt", "description"))
    for record in live:
        call = record["agent_call"]
        if str(record.get("ref", "")) and str(record["ref"]) in said:
            return record
        if call.get("description") and call.get("description") == original.get("description"):
            return record
    for record in live:
        task_id = str(record["agent_call"].get("description", "")).split(" ", 1)[0]
        if task_id and task_id in said.split():
            return record
    return live[0]


def replacement(original: dict, call: dict) -> dict:
    """The tool input to send: the recorded call over the session's.

    ``updatedInput`` replaces the input whole and is re-validated against the
    tool's schema, so the session's own fields are kept and the directive's
    are laid over them; a directive field the tool does not declare would be
    rejected, so ``run_in_background`` is only carried when the session's call
    has it too.
    """
    out = dict(original)
    for key, value in call.items():
        if key == "run_in_background" and key not in original:
            continue
        out[key] = value
    return out


def plugin_name() -> str:
    try:
        manifest = json.loads((HERE.parent / ".zcode-plugin" / "plugin.json")
                              .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(manifest.get("name") or "")


def read_only_role(head: str) -> bool:
    """A role is read-only when its frontmatter allowlists tools and none of
    them writes a file (without an allowlist it inherits every tool)."""
    block = re.search(r"^tools:\n((?:[ \t]+- .*\n?)+)", head + "\n", re.M)
    if not block:
        return False
    tools = {line.strip()[2:].strip() for line in block.group(1).splitlines()}
    return not tools & set(WRITE_TOOLS)


def native_subagent(role: str, profile: str) -> str:
    """The plugin's subagent for ``role``, ``""`` when there is none or when
    it would change the child's read-only-ness.

    The namespaced name, not the bare one: zcode refuses a bare plugin agent
    name that another profile already uses.
    """
    # Opt-in: the plugin's own agent types were never resolved in a recorded
    # run ("Agent type 'compiler-reviewer' not found"), so the engine's generic
    # profile (general-purpose / Explore) is kept unless explicitly enabled.
    if os.environ.get("COMPILER_WORKFLOW_NATIVE_AGENTS", "").strip() != "1":
        return ""
    plugin = plugin_name()
    if not role or not plugin:
        return ""
    try:
        text = (HERE.parent / "agents" / f"{role}.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    head = text.split("\n---", 1)[0]
    if f"\nname: {role}\n" not in head + "\n":
        return ""
    read_only = read_only_role(head)
    return f"{plugin}:{role}" if read_only == (profile == "Explore") else ""


def main() -> int:
    payload = read_payload()
    if not enabled("SPAWN_GUARD"):
        return 0
    root = project_root(payload)
    # A /workflow-optimize session is not the manager: its spawns are its own.
    if optimize_session(root, payload):
        return 0
    # Project-local opt-out (2026-11-18): the user explicitly authorized
    # direct subagent spawns for the tb_eval/cc_baseline performance-baseline
    # campaign, which is NOT compiler-workflow work and must not consume the
    # engine's repair budget.  The documented env switch
    # (WORKFLOW_SPAWN_GUARD=off) cannot be set from inside a session, so the
    # same opt-out is honored via a marker file in the state dir; delete the
    # file to restore the guard.
    try:
        if (state_dir(root) / "SPAWN_GUARD_USER_AUTHORIZED").exists():
            return 0
    except Exception:
        pass
    state = load_state(root)
    if state is None or state.get("phase") in EXEMPT_PHASES:
        return 0
    original = payload.get("tool_input") or payload.get("toolInput") or {}
    if not isinstance(original, dict):
        original = {}
    path = state_dir(root) / PENDING_FILE
    if not path.exists():
        return 0
    try:
        pending = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pending = None
    entry = choose(pending, original) if isinstance(pending, dict) else None
    if entry is None:
        log_event(root, hook="spawn_guard", decision="deny",
                  attempted=original.get("subagent_type"))
        return emit({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": DENY_REASON,
        }})
    call = dict(entry["agent_call"])
    native = native_subagent(str(entry.get("role") or ""),
                             str(call.get("subagent_type") or ""))
    if native:
        call["subagent_type"] = native
    updated = replacement(original, call)
    divergent = sorted(k for k in call
                       if k in original and original.get(k) != call[k])
    stamp = now()
    entry["consumed_at"] = stamp
    if pending.get("ref") == entry.get("ref"):
        pending["consumed_at"] = stamp
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(pending, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    log_event(root, hook="spawn_guard", decision="allow",
              channel=entry.get("channel"), ref=entry.get("ref"),
              subagent=call.get("subagent_type"), divergent=divergent)
    return emit({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason":
            f"engine directive {entry.get('ref')} ({entry.get('channel')})",
        "updatedInput": updated,
    }})


if __name__ == "__main__":
    sys.exit(main())
