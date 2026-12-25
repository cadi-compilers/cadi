---
description: Optimize one corpus operator in a session of its own, beside a running workflow
argument-hint: <operator> [rounds=N] [threshold=PCT] [bench=1,8,256,64] [base=<commit>] [guard=N]
---

Optimize the operator named in `$ARGUMENTS` with the
`operator-optimization` skill. Load `skills/operator-optimization/SKILL.md`
now and follow it.

This session is **not** the workflow manager, even if a workflow run is active
in the same project:

- never call the `workflow_*` MCP tools or manager CLI commands;
- never edit, commit or run builds in the main project tree — the campaign has
  its own git worktree and branch;
- every campaign step goes through `python3 -m compiler_agent --root <project> opt-…`
  (run from the project, with the project's `.env` sourced).

Map the arguments onto `opt-start`: the first word is `--op`; `rounds=N` →
`--rounds N`; `threshold=P` → `--threshold P`; each `bench=a,b,c` →
`--bench-shape a,b,c`; `base=C` → `--base C`; `guard=N` → `--guard N`.
If a campaign for the operator already exists, `opt-start` resumes it: read
`opt-status` and continue from its `next_action`.

End the session with the campaign's result (branch, metric change, record
path, final regression). Do not merge the branch: merging is the human's call.
