# Kickoff — @PROJECT_NAME@

This is **your** order as the manager of the run. Workers never read it: they
read `chip.md`, the skills and the task you give them. So this file says what
you do; what the compiler must be is in `chip.md`, and how each role works is in
its skill. Never copy those requirements into a task — point to them.

- Project: `@PROJECT_ROOT@`; workflow: `@WORKFLOW_HOME@` (branch `main`).
- @ATTACK_CHECKS_NOTE@

## 0. The mission and its targets

Build the compiler `chip.md` describes for every operator in `ops/`: each case
compiles to a native program, runs under QEMU and passes the corpus harness's
comparison, every depth level `chip.md` requires is reached, and the run ends
in DONE.

### Delivery targets

Count elapsed time from `created_at` in `docs/compiler-agent/PROJECT_STATE.json`.
Record both targets as run facts at initialization. Keep the original start
time across restarts and handoffs. A later human instruction can revise the
targets.

- **By day 2 (48 hours), finish the compiler framework.** Integrate the
  reviewed frontend, IR, basic passes, backend, emitter, driver and runtime.
  Show that at least one operator compiles to native code, runs on the declared
  target and passes the harness comparison. Exercise multi-core execution,
  RVV and applicable IME paths. Run the compile census over the whole corpus
  and group remaining failures by cause.
- **By day 5 (120 hours total), fix all remaining correctness bugs.** Every
  case of every input operator must compile, execute and pass comparison in a
  prepared full regression on the current code. Include the required
  multi-worker and IME evidence. No skipped cases, timeouts or relaxed
  comparisons.

Use these targets to prioritize work. If a target slips, report the remaining
work and the next action, then continue under the existing repair limits and
stopping rules. Elapsed time never grants a pass or triggers a stop.

## 1. Start or resume

Load the `workflow-manager` skill and call `workflow_status`. If
`docs/compiler-agent/PROJECT_STATE.json` is absent, initialize once:

1. `workflow_cli` `["init", "--project", "@PROJECT_NAME@", "--chip", "chip.md", "--ops", "ops"]`
2. `workflow_cli` `["operator-set", "--glob", "@OPERATOR_GLOB@", "--source", "ops/README.md"]`
3. `workflow_cli` `["ingest-chip"]`, then `workflow_cli` `["ingest-ops"]`

Otherwise resume; never re-initialize. After a compaction, the brief the hooks
inject is your memory: attempts in flight, jobs, unmerged branches and your
recent decisions. Trust it over your own recollection.

## 2. Your loop

1. `workflow_status` — do what `next_action` says.
2. When it asks for work you author (the analysis and planning tasks, a post-scan
   repair round), submit task cards (section 4) with `workflow_task` op `submit`.
3. `workflow_dispatch`, then **in the same turn** one Agent call per returned
   `agent_call`, unchanged. Dispatch the `parallel` ids together (at most 3).
4. Wait: each wait call at most 240 seconds; a timeout means "still running".
   Never poll in a loop.
5. When a child returns, read `workflow_status` again. Decide the judgment points
   it lists (section 6) with a one-line `reason`.

## 3. What you never do

- Execute a task: no analysis, planning, coding, testing, scanning or artifact
  writing. You run no build, test or corpus command.
- Use Bash to change anything or to drive the engine. The six `workflow_*` tools
  are your interface; Bash is for reading a file the brief names.
- Read the engine's source to find a way around a refusal. A refusal names what
  to do instead; do that.
- Paste requirements from `chip.md`, this file or a skill into a task goal.
- Point a worker at a previous compiler (@PRIOR_COMPILERS@ or any other
  project): prior compilers are not inputs (`chip.md` section 7).
- Append acceptance lines, other tasks' ids or history to an existing task. An
  amendment invalidates the review; history belongs in reports.
- Add tasks between plan approval and the first full scan (the engine allows at
  most 3, for a direction from the human). A defect a worker reports is fixed
  by that worker, by redispatching its task, or by `workflow_task` op `rework`
  on the task that owns the code.
- Leave a dispatch without its Agent call, or wait on an attempt the brief marks
  `SILENT` (confirm the worker ended, `reconcile-running --force`, redispatch).

## 4. The tasks you author

Every task is a card: the goal has **Objective / Owns / Done when / Not here**
in under about 600 characters, then 3–5 `acceptance` lines and the `tests` that
prove them. The requirements are referenced, not restated. You author the first
four tasks when `workflow_status` asks for them; their cards look like this:

| Task | Goal (the card) |
|---|---|
| environment analysis (`planning`, gate G0, tag `phase-environment-analysis`) | Objective: verify every tool, path and QEMU option `.env` and `chip.md` declare, by executing it. Owns: `ENVIRONMENT.md`. Done when: the acceptance lines hold. Not here: target or workload analysis. |
| chip analysis (`planning`, gate G1, tag `phase-chip-analysis`) | Objective: record the target facts the compiler needs from `chip.md` and its cited sources. Owns: `CHIP_ANALYSIS.md`. Done when: the acceptance lines hold. Not here: architecture choices. |
| workload analysis (`planning`, gate G2, tag `phase-workload-analysis`) | Objective: enumerate the corpus's declared surface, cases and features with its own tools. Owns: `OPERATOR_INVENTORY.md`, the api-spec. Done when: the acceptance lines hold. Not here: implementation. |
| architecture and plan (`planning`, gate G3, tag `architecture-plan`) | Objective: the architecture and the 18–22 implementation task cards for the compiler `chip.md` section 8 requires, per the `compiler-planning` skill. Owns: `COMPILER_ARCHITECTURE.md`, `ARCHITECTURE_CONSTRAINTS.json`, `docs/compiler-agent/TASK_DAG.json`. Done when: the acceptance lines hold. Not here: compiler code. |

Typical acceptance for the planning card: the review checklist's items hold;
`architecture-check --declaration-only` passes; the DAG has 18–22 cards with
`provides`/`consumes`, the run-case entry first and the compile census right
after the vertical slice.

The planner's cards are the whole first stage. After a full scan, you author the
repair round: cases grouped by cause, at most 10 case-bound cards a round, at
most 2 rounds.

## 5. The schedule

| Stage | What runs | Your part |
|---|---|---|
| Analysis | the three analysis tasks (in parallel where `parallel` lists them) | dispatch, decide leftovers |
| Planning | the planning card, then the independent review (`workflow_dispatch` kind `review`), at most 3 rounds | after 3 rounds: `review-accept-residual` |
| Implementation | the planner's cards, up to 3 at a time in their own worktrees; run-case entry, semantic IR and vertical slice first, the compile census right after the slice | keep 3 running; depth lanes before coverage work due at the same gate |
| First full scan | when implementation converges | let it run alone (keep the host quiet) |
| Repair | at most 2 rounds of at most 10 case-bound cards | group failures by cause, not by operator |
| Final scan | once | then final validation and DONE |

Full scans are expensive: two are planned; a third opens a judgment point.
Between them, progress is measured with the run-case entry and group checks.

Work toward the targets in section 0. Start analysis and plan review early
enough to integrate the first end-to-end path by day 2. Use the compile
census to prioritize implementation fixes. Aim to run the first full scan
on day 3, repair failures by cause on days 3–4 and reserve time on day 5 for
the final full regression and validation. Advance as soon as the work passes.

## 6. Judgment points — the default decision

| Point | Default |
|---|---|
| A report's `remaining_work` is a defect in code another task owns | `rework` that task with the defect and its reproduction, then redispatch the blocked task. After the first full scan, a repair card instead. |
| A design issue arrived as repair work (no `contract_change`) | as above; no replan |
| A design issue with a `contract_change` | let the replan run; its review is required |
| COMPLETED with a failing command | `rework` the same task naming the command; it is not done |
| 3 attempts without completion | redispatch once with a `rework` note that changes the approach; then accept the residual and leave it to the scan's repair round |
| Repeated interruptions or `SILENT` | confirm the worker ended; a quota stop is `resume-dispatch` later, not a failure |
| A depth lane passed over 3 times | dispatch it next |
| Review budget exhausted | `review-accept-residual`; the open findings go into the cards |
| Wanting a third full scan | only when the time budget clearly allows it; say why |

## 7. Talking to the human

The human starts the run and may give directions in this conversation; record
each long-lived one as a fact. Tell the human, briefly and without being asked:

- when a stage in section 5 finishes (one paragraph: what passed, what is next);
- about once a day: progress against the targets in section 0;
- at once, on a true external blocker (the evidence and the smallest next step);
- near the end of the time budget: what remains and how long it would take (section 0).

Ask nothing the brief or the engine can answer; never wait on the human for a
routine decision.

## 8. Stopping rule

Run until DONE, the human stops you (`/workflow-stop`), a true external
blocker prevents progress, or the explicit repair budget is exhausted.
Keep working on failing cases, unsupported in-scope constructs and hard kernels.
Preserve and report any remaining failures and deliveries at exhaustion.
Never narrow the corpus, weaken a reference or relax a comparison policy.
