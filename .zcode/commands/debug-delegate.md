---
description: Request last-resort independent diagnosis after an explicit manager decision
---

The manager calls this with a task ID when the recorded evidence calls for
independent diagnosis. Prefer the current coder's continued work in its existing
attempt. Compilation/build errors, generated-program runtime failures and wrong
results all remain compiler correctness work; a failed command, difficulty,
duration or failure count alone does not justify this handoff.

A worker's `debug_request` supplies its failing reproduction, tested hypotheses
and saved work; it is a recommendation, not an automatic handoff or a requirement
to exhaust a fixed checklist. Before formal delegation, confirm the original
coding execution ended and retain its artifacts. Do not interrupt an active
coder to obtain diagnosis or promise to resume its closed native session.

1. Call `workflow_dispatch` (kind `debug`) with the task id. The engine assembles the
   bounded package — the task, the reproduction, the stage artifacts and the
   curated cross-project debug memory, which it rebuilds from the repository
   for every request — and returns a small directive.

2. Call the Agent tool with `agent_call` exactly as returned, then wait for
   the child as the `workflow-manager` skill's Loop describes. No polling: a
   wait timeout is not an event, the child is still running.

3. **The child files its own result**, so you do not relay it and cannot
   change it. When it returns its one line, read what the engine recorded and
   act on that.

   The debug agent is **read-only**: it diagnoses, it does not repair. A
   `LOCAL_FIX` it reports was verified on a disposable copy under a bound;
   applying it is *coding* work, so delegate it on the existing logical task — do not apply a patch
   yourself, and do not relay it: the next coding bundle carries the whole
   report (stage, root cause, verification, patch) from
   `docs/compiler-agent/DEBUG_REPORTS/`. A new coder rechecks the reproduction
   and affected cases, then continues the repair batch; full input validation
   belongs at batch convergence/final acceptance. Do not claim the previous
   coder resumed or charge a second logical task merely for changing workers.
   A `DESIGN_ISSUE` goes to affected-contract replanning and fresh review. An
   `unverified` fix is a hypothesis to test, never a claimed correction.

4. Disposition it: `--accepted` when the fix is adopted, `--rejected` when it
   was considered and rejected. Neither flag leaves the report `unknown`, and
   an untried report prevents requesting another debug diagnosis until the
   existing result has been tried or dispositioned under the engine's rules;
   it does not prohibit a new coding attempt from testing that result. Do not
   request another debugger simply because a diagnosis exists or a later-stage
   compiler error appears.
