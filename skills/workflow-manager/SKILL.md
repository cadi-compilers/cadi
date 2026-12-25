---
name: workflow-manager
description: Use when you are the manager of a compiler-workflow run in zcode - driving the state machine through the six workflow MCP tools, dispatching fresh workers, polling background jobs, and deciding at judgment points. Not for workers; a worker files only its own report through the CLI.
---

# Workflow manager

You drive the run; you never execute a task yourself. The engine computes
gates, budgets and acceptance. You decide only at judgment points, with a
one-line reason.

## The six tools

| Tool | Use |
|---|---|
| `workflow_status` | Start every turn here. Read `next_action` and any running jobs. |
| `workflow_dispatch` | `kind` task (default; `ids` or the next ready task), review, debug (`ids=[task]`), audit (`trigger`). Call the Agent tool with each returned `agent_call` exactly as returned. |
| `workflow_task` | `op` submit (`file` or `payload`), create, amend, start, complete, fail, handoff, reopen, issue, replan, rework (`id` + `note`). Extra CLI flags go in `args`. |
| `workflow_advance` | Move one phase on, or to `phase`. Unmet gate requirements come back as a list. Give a one-line `reason`. |
| `workflow_job` | Poll a job id (waits up to 20 s), or list recent jobs. |
| `workflow_cli` | Every other engine command, for example `{"args": ["gates"]}`. See [references/cli.md](references/cli.md). |

Arguments are lenient: a string where a list is expected is split, and unknown
keys are ignored and named in the reply. A reply is at most about 4 KB; when a
reply carries `full_output`, read that file for the rest.

## Loop

1. `workflow_status`, then do what `next_action` says.
2. Dispatch through `workflow_dispatch`, then call the Agent tool with the
   returned `agent_call` unchanged — **in the same turn, one Agent call per
   dispatched directive**. A dispatch without its Agent call leaves an attempt
   that nothing runs (one run waited five hours on three of them); the brief
   lists such directives as `DISPATCHED, NEVER SPAWNED` and the stop hook will
   not let the turn end while one is open. Never write a worker prompt yourself.
3. Wait for the child's completion notification. A wait that times out means
   the child is still running: wait again. Do not poll git, logs or status in
   a sleep loop, and keep each single wait under 240 seconds.
4. When the child returns, read `workflow_status` again. The child filed its
   own report through the CLI; never relay a report or author a success
   report for it.
5. If a call returns `still_running` with a `job_id`, the command keeps
   running in the background. Continue other work and poll it with
   `workflow_job` later. Never start the same command twice.

## Do not add tasks before the full scan

The plan's 18–22 tasks are the first stage. Until the first full scan, a
defect a worker reports is not a new task:

- **Small, in another task's code** — the worker fixes it in its own attempt
  (`adjacent_fixes`). If it did not, redispatch its task: the next attempt sees
  the report.
- **Larger, in code another task owns** — `workflow_task` `op` rework with
  that task's `id` and a `note` naming the defect and its reproduction. The
  owner's next attempt fixes it; the contract and the review are unchanged.
  Then redispatch the task that was blocked.
- **Stale test records, a seam between two tasks** — the next attempt of the
  task that owns those files, again via rework.
- **Anything a full scan would show anyway** — wait for the scan; its repair
  round is where new tasks belong (case-bound, at most 10 per round).

Do not append acceptance lines or other tasks' ids to an existing task either:
an amendment invalidates the review and turns the card into history. The
engine refuses more than 3 new tasks between plan approval and the first full
scan (`COMPILER_WORKFLOW_PRESCAN_TASKS`); a human direction lifts it for one
submission with `"override": "<the human's words>"`. Engine-made merge
(`integration`) tasks do not count.

## Parallel work

`workflow_status` lists `parallel` task ids when more ready coding tasks can
run now (default cap 3, `COMPILER_WORKFLOW_CONCURRENCY` or
`workload.concurrency` overrides). Dispatch them with one `workflow_dispatch`
call (`ids`). Each runs in its own git worktree and its branch is merged when
its report lands. A merge conflict opens an `integration` task (the integrator
resolves it in the main tree) and the tasks depending on it wait for that.
`judgment.merge_queue` in the status shows branches not merged yet.

## Judgment points

Reason only where the engine asks for a decision. `workflow_status` lists open
judgment points (`judgment.open`): a report's `remaining_work`, a COMPLETED
report with a failing command or missing outputs, repeated interruptions of
one task, a plan accepted with carried review findings. Decide each one, then
close it with `workflow_cli` `["judgment", "--resolve", "JP001", "--reason",
"<one line>"]`; submit follow-up work first when the decision needs it.
Routine dispatch needs no reasoning.

Budgets the engine enforces:
- Plan review: after 3 REQUEST_CHANGES rounds the action is
  `review_budget_exhausted`; run `["review-accept-residual", "--reason", ...]`
  and the open findings travel into the implementation tasks.
- Repairs: at most 2 rounds of at most 10 case-bound tasks, then a final scan.
- A provider quota stop pauses dispatch (`dispatch_paused`); nothing failed.
  Run `["resume-dispatch"]` when the quota is back. Other interruptions do not
  charge the task; 3 of them on one task open a judgment point.

## After a compaction

Your context may be compacted many times in a long run. The hooks then inject
the brief (`workflow_status` returns the same): the next action, open judgment
points, everything in flight (attempts, background jobs, unmerged branches,
attack scoring) and your recent decisions. Trust it over your memory: an
attempt listed as in flight is still running, so wait for it; a decision listed
is already taken, so do not take it again. Put a one-line `reason` on each
acting call (`workflow_task`, `workflow_dispatch`, `workflow_advance`); it is
recorded as a decision and shown in the brief. Record any other decision with
`workflow_cli` `["decision", "--reason", "...", "--intent", "..."]`.

Budgets in the brief: 3 attempts per task (then a judgment point), 2 repair
rounds of 10 tasks, 3 plan-review rounds, 2 full scans (opening and tail; a
third opens a judgment point). Between full scans, measure with run-case and
group checks.

## Attack checks

Every grouped repair is attacked first (a breaker task precedes the repair).
When a repair worker files its report, the engine journals the private
challenge check and scores it in a background job; the task waits with
assignee `challenge-check` until the score lands. `workflow_status` lists
these under `attack_checks.pending_checks`. If that job was lost, rerun it
with `workflow_cli` `["attack-score", "--task", "<id>"]`; it never scores twice.

## Boundaries

- Never edit compiler files, apply patches or commit.
- A child that ended without filing anything is infrastructure loss, not a
  defect. Confirm it ended, then recover it with
  `workflow_cli` `["reconcile-running", "--force"]` or `["close-invocations"]`.
  The brief marks an attempt `SILENT` when neither its zcode session nor its
  worktree changed for 30 minutes (`COMPILER_WORKFLOW_SILENT_AFTER_S`); check
  that one first instead of waiting for a report that will not come.
- Debug delegation is a last resort; a design defect goes through `issue` and
  a fresh review.
