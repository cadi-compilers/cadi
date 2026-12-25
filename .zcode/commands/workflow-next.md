---
description: Show the next ready task and delegate it
---

Call `workflow_status`. It returns a **handle** — the task id, capability, gate,
goal and worker profile — not a context bundle: the reconstructed context is
the *worker's*, and the delegation rebuilds it for the child.

Then delegate it with `/task-delegate <task-id>`.

**Never execute the task yourself.** You own the run, not one task. If the
phase's work has no task yet, use the current guidance to define tasks and
submit them through `workflow_task` (op `submit`). The engine prepares full verification
when needed. The planner designs the architecture and initial implementation
plan; the manager submits tasks and organizes post-scan repairs.

Keep the current coder working inside its attempt; a failed local command is
not a request for another task, terminal FAILED or debug handoff. Compilation,
build, generated-program runtime and comparison failures use the same compiler
repair loop, with their actual stage diagnostics retained. Use affected-case
checks within a batch, and consolidate full scans at batch convergence or final
acceptance; current full evidence may be reused, local passes cannot grant G8.

When `workflow_status` returns `organize_repairs`, you own the post-scan task
split: read `next_action` from `workflow_status`, then use `workflow_task` (op `submit`)
with evidence-based diagnostic or coding tasks, dependencies and budget
allocations. Do not delegate ordinary debug task splitting to the planner.
Implementation-plan defects return to the planner; architecture contract defects
require a DesignIssue and fresh review. Do not dispatch a null
task: `await_repairs` waits for existing work; submit diagnostic tasks only
when needed. `budget_exhausted` preserves state and reports
the runtime limit without claiming completion or repeatedly restarting.

The existing attack prerequisite belongs to each case-bound coding repair group,
not each failed command; sealed questions are reused, including for compilation
failures with no executable. Debug is only a last resort when the manager has a
concrete reason for independent diagnosis, not a failure-count policy. Use
existing tools and project scripts; do not create a test scheduler or require
debugger evidence before an ordinary repair can begin.
