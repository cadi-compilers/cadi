---
description: Delegate one task attempt to a fresh subagent and let the engine do the rest
---

Delegate task `$ARGUMENTS` (the task id). The manager never executes a task
itself, and **every parameter of the delegation is the engine's decision** —
you are the transport, not a decision-maker.

This is the current harness transport contract; it is not permission to replace
a live coder on every failed test. One attempt includes repeated reproduction,
diagnosis, changes and local comparison using existing tools/project scripts.
Compilation/build errors, generated-program runtime errors and comparison
mismatches are compiler correctness defects in that same loop. A command-level
failure is not by itself a terminal TaskReport or a reason to call debug.

1. Call `workflow_dispatch` with the task id (omit it for the next ready
   task). The engine starts the attempt, writes the worker's contract to
   `docs/compiler-agent/TASK_INPUTS/`, and returns a small directive:

   ``
   {invocation_id, task_id, attempt,
    agent_call: {subagent_type, description, run_in_background, prompt},
    input_path, system_path, prompt_path, wait, on_return}
   ``

   If the call runs in the background, `wait` is the engine-priced policy
   (`first_check_after_s`, `interval_s`, `give_up_after_s`), derived from
   this project's own finished delegations. Follow those numbers; never
   invent your own.

2. Call the Agent tool with `agent_call` **exactly as returned**. Do not
   choose the profile, do not assemble a prompt, do not change
   `run_in_background`, do not append anything — least of all conversation
   content. The child reads its contract from the two files itself; that is
   why this directive is ~1,600 characters instead of ~71,000, and why the
   bundle never enters your context.

3. Wait silently. Wait on the foreground call, or yield for the completion
   notification when the runtime returns a running handle. Any single blocking
   wait call (TaskOutput with block, a sleep) is at most 240 s
   (`wait.max_single_wait_s`); re-enter the wait after it returns. Do **not** create
   shell sleep loops, poll git/logs/status to infer completion, or read the
   child's transcript — every one of those pulls material into your context
   for no benefit, and an unchanged working tree is not evidence that a child
   is stuck. Do not mark the run finished while waiting, and dispatch another
   task only when `workflow_status` lists it under `parallel` (its own worktree).

   **A wait primitive returning a timeout is not an event.** It means exactly
   one thing: the child is still running. Re-enter the wait. Inspect status
   on an explicit user request and on nothing else; a reported timeout is
   not an error, and it is not a reason to inspect. The single exception is
   a child you have **confirmed ended** without filing a report — then, and
   only then, follow step 5.

4. **The child files its own report.** You do not relay it, and you cannot
   author one on its behalf. When the child returns its one-line verdict, read
   the engine's state (`workflow_status`) and act on what the engine recorded:

   - the task is `DONE` → take the next task;
   - the task failed → the terminal report has closed that attempt. Inspect
     evidence and remaining budget; normally continue coding via an explicit
     retry by task ID or a submitted repair linked by `parent_task`. The fresh
     bundle retains prior findings. `/debug-delegate` is a last resort only
     when independent diagnosis is justified, not an equal default option or
     a response to a failure count. Do not promise to resume the ended coder;
   - a design issue was raised → the engine moved to replanning;
   - an external blocker was recorded → decide with `/audit-delegate`.

   Do not apply a patch yourself and do not edit compiler files.

5. If the child was cancelled or crashed without filing a report, first confirm
   that its execution has ended. Recover the unreported invocation through
   `reconcile-running --force` or `close-invocations`, then delegate again.
   A wait timeout is not confirmation of exit. These recovery commands close
   multiple invocations: confirm all affected executions ended before using
   them. Do not manufacture an implementation `FAILED` report from a transport
   error; interruption alone is not evidence of a compiler defect.

6. If `workflow_dispatch` refuses because a previous delegation never
   reported, wait for a live worker or follow step 5 after confirming exit.
   A task left `RUNNING` by a session that ended is an
   orphan: it returns to the retryable pool without consuming its failure
   budget, because infrastructure loss is not a code defect.
