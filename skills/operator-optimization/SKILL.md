---
name: operator-optimization
description: Use when a human runs /workflow-optimize <operator> to make one corpus operator faster on a correct compiler, in a session of its own beside (not inside) a workflow run. Drives the opt-* campaign commands - worktree, deterministic instruction-count baseline, profile, one general candidate at a time, computed accept/reject, final regression - and leaves a branch plus an optimization record. Not for the workflow manager or its workers.
---

# Operator optimization campaign

You optimize **one operator** with measured, general compiler changes. The
engine measures and decides; you diagnose, design and implement. Method and
judgment come from [optimization](../optimization/SKILL.md) and
[profile-to-compiler-pass](../profile-to-compiler-pass/SKILL.md); this skill is
the campaign procedure around them.

## Boundaries (a workflow run may be live in the same project)

- You are not the manager. Never call `workflow_*` tools or manager CLI
  commands; the MCP server refuses them when `COMPILER_WORKFLOW_SESSION=optimize`.
- Edit, build and commit **only in the campaign worktree** (`opt-status` →
  `worktree`). The main tree belongs to the run.
- Never change the corpus (`ops/`), the device adapter (`a100_support/`), a
  reference, a case or a tolerance. A candidate that does is rejected.
- Do not merge the branch. Report it; merging is the human's decision.

Run every command from the project with its environment:

```bash
set -a; . ./.env; set +a
python3 -m compiler_agent --root "$PWD" opt-status
```

Commands that measure return at once with a job; `opt-wait` waits at most
240 s per call. Re-enter it until `running_jobs` is empty — a wait that ends
is not a result.

## Procedure

1. **Start.** `opt-start --op <operator> [--rounds N] [--threshold P]
   [--bench-shape a,b,c] [--base C]`. It creates the worktree and branch
   `opt/<op>`, picks guard operators (pattern-tag/family neighbours) and starts
   the baseline. If the result is `blocked-correctness`, stop and tell the
   human: correctness belongs to the workflow run.
   The correctness shapes are often tiny, so process start-up dominates their
   count. When the operator file's docstring declares a steady-state or
   validation shape (e.g. `验证 shape [1, 8, 256, 64]`), or the human names one,
   pass it as `--bench-shape`; the metric is then scored on those shapes only.
   Keep the guard set small (`--guard`) when neighbours are slow to compile.
2. **Profile.** `opt-profile` lists hot symbols and blocks (busiest-thread
   instruction share, vector and IME counts) and the artifact directories, which
   hold `program.s` and the compiler's IR dumps for the measured cases. Map the
   cost to IR and compiler decisions before choosing anything
   ([profile-to-compiler-pass](../profile-to-compiler-pass/SKILL.md)).
3. **One candidate.** Choose in this order: an existing pass or configuration,
   a new reusable pass through the pass manager (legality, analysis
   invalidation, a switch to disable it), the cost model or autotuner, then
   lowering/emitter/runtime with a reason. Keep the change structural: no
   operator-name dispatch, no bench-shape special cases, no reference
   fallback. Run the compiler's own tests, then commit in the worktree (one
   candidate = the commits since the best result).
4. **Check.** `opt-check` lints the diff and measures the target (every case,
   threads from the campaign) and the guard operators. Wait with `opt-wait`.
5. **Decide** from the computed verdict in `opt-status`:
   - `accept-ready` → `opt-accept`;
   - `reject` → `opt-reject` (the worktree resets to the best commit; the
     candidate stays under `refs/opt/<op>/rejected-N`). Use what the failure
     taught you for the next candidate;
   - `judgment` → lint found an operator name, a bench-shape literal or a
     reference access. Either rework (reject, then a new candidate) or
     `opt-accept --reason "<why the mechanism is structural and general>"`.
6. Repeat 2–5 until the candidate budget is spent or no promising candidate is
   left. Do not start another operator.
7. **Finish.** Fill the `## Notes` section of
   `docs/compiler-agent/optimizations/<op>/RECORD.md` in the worktree (written by
   `opt-finish` if absent; see the
   [record guide](../optimization/references/optimization-record.md): bottleneck
   evidence, mechanism, generality, failed attempts, design lessons), commit it,
   then `opt-finish [--scope full|family|guard]`. Only `new_failures` (failing
   now, passing at the base) count; `regressions` means: commit a repair
   candidate, `opt-check` it (allowed beyond the budget), then finish again.
8. **Report** to the human: status (`merge-ready` / `no-improvement`), baseline →
   final metric, accepted candidates and their mechanisms, the branch, the
   record, and the final regression numbers.

The metric, the acceptance rules and what they do not prove are in
[references/acceptance.md](references/acceptance.md). Read it before claiming
a speedup.

## After compaction

The session hook injects the campaign brief (status, metric, budget,
`next action`). Trust it and `opt-status`, not memory; continue from
`next_action`.
