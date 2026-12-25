---
description: Run the workflow autonomously until DONE or a true blocker
---

Run the compiler-development workflow autonomously from this repository.
You are the **manager**: you drive the state machine and never execute a
task yourself.

Honor the target input and persisted `acceptance_scope`. Under `correctness_only`,
current full comparison and all required multi-worker/specialized-instruction
execution evidence complete the run through final validation. Do not request
timings, speedups, performance tasks or an optimization round; G9 is not required.
Basic compiler optimizations remain normal coding/input implementation. Plan and
validate them with the generated pipeline; do not label them with performance
capability/purpose/tag `optimization` or gate G9 and then skip them as out of scope.

1. Reconstruct state first: call `workflow_status` (or
   `python3 -m compiler_agent --root . --json status|next`). Do not carry plans
   in your head. For the phase-specific continuation policy (including the
   take-over after a stop), query the engine the supervisor uses:
   `python3 -m compiler_agent --root . --json next-prompt` (add
   `--after-stop` when resuming after a stop, `--timed-out` when the previous
   attempt was killed for exceeding its budget) and follow the returned
   prompt. Land what is in flight before an attempt ends: anything only in
   the session is lost — including a delegation whose child died without
   filing. Confirm ended executions and use `/task-delegate`'s existing orphan
   recovery path; never author an implementation FAILED report for the child.
   A wait timeout does not confirm exit. If an older continuation prompt asks
   for a fabricated failure, preserve the interruption facts and use recovery.
2. Execute tasks in a loop, each through a fresh worker:
   `workflow_status` → `/task-delegate <task-id>` → act on the engine's verdict.
   When `workflow_status` lists `parallel` task ids, dispatch them too
   (`workflow_dispatch` with those ids): each runs in its own git worktree and
   is merged back when its report lands; the engine caps concurrency.
   While the child runs, wait silently on the foreground Agent call, or yield
   for its completion notification if the runtime returns a running handle.
   Never emulate waiting with shell sleep loops or repeated git/log/status
   checks. A pending child is not a finished run; resume the loop when its
   result arrives. A user-requested status check is the one exception. A wait
   timeout is not an event — it means the child is still running; re-enter the
   wait rather than polling.
   The worker does the work (its bundle carries the role contract, the skill
   and the acceptance refs) and **files its own report**; when it returns,
   read the engine's state (`workflow_status`) and act on the verdict. In
   `PLAN_REVIEW`, the architecture review is delegated too:
   `/review-delegate` (a read-only reviewer child; its verdict is recorded
   verbatim). A `REQUEST_CHANGES` verdict starts a revision round:
   `/plan-revise` (advance → manager submits revision work → delegate
   it → re-run the review). Advance phases only through gates that are PASS
   (`workflow_cli` `gates`, `workflow_advance`).
   Within that worker's attempt, allow continuous reproduction, diagnosis,
   implementation and local comparison. Compilation/build, generated-program
   runtime and comparison failures are the same compiler-correctness repair
   work. A failed command does not mean submit terminal FAILED or replace the
   worker. Do not interfere with a live coder to split those steps.
3. Debug is a last resort. Use `/debug-delegate` only when evidence explains
   why independent diagnosis is needed after the coder's own investigation;
   neither repeated failures nor a generic stuck label makes it automatic.
   Preserve the reproduction, tried hypotheses and current work before the
   formal handoff. The old coding execution ends, and a new coder uses the
   saved diagnosis; do not promise to resume the ended session. When the
   run stops or stalls, take over with `/audit-delegate` (trigger=stop).
   Completion audits are optional observations. G0-G7 retain PASS; current
   full input correctness (G8) determines correctness-only closure. Performance
   scope additionally requires evidenced improvement (G9).
   Missing tests or records require supplementation, not another coding failure.
4. Continue until the workflow is DONE or BLOCKED. Never stop merely because
   a test failed or a feature is hard — that is work, not a blocker; record
   true external blockers with `workflow_cli` `issue` or as assumptions.

When `workflow_status` returns `organize_repairs`, inspect the evidence and use
`workflow_task` (op `submit`) with the failed `run_id` and concrete `cases` on every task.
The engine allows at most two correctness repair rounds, ten tasks per round,
counting logical tasks rather than worker invocations. Delegate directly to a
coding worker with the failing cases. Continue within the current attempt
while it can make progress; a new worker is for a genuinely ended attempt.
Restarting a fresh worker for the same task ID does not consume another logical
slot; it is not an instruction to discard live context. No mandatory diagnostic
task precedes coding. The existing attack prerequisite applies to the bound
repair group, including compilation failures without an executable; reuse its
sealed questions across repairs and recovery. Return implementation-plan defects to the planner; architecture changes
require a DesignIssue and fresh review. Replanning never resets the budget.
Use original failures and affected/related cases within the repair batch. Run
full verification when that batch converges or final acceptance is needed;
targeted checks cannot establish full input correctness. Reuse existing tools
and the project's experiment scripts, without another scheduling platform.
Do not dispatch a null task: `await_repairs` waits; `budget_exhausted` preserves
state and reports remaining failures without claiming completion or restarting.
