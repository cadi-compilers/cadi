# Coding discipline and per-stage depth

> Restored from the workflow as of 2026-10-30 (before the 10-31 simplification), because these rules were learned from failed runs. Where this text and the current workflow differ, the current workflow wins: depth levels come due at **G5 / G7 / G8** (L3 is required by G8 even in a correctness-only run; there is no G9 in that scope); a depth level is landed by a task tagged `depth-lane` and `depth:<component>:L<n>`, one level of a component per task; the manager's tools are `workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`, `workflow_job` and `workflow_cli`; performance rounds are out of scope unless the acceptance scope includes performance.

## Purpose
Implement one task, completely, without changing anything outside it.

## Inputs
The context bundle for the task:
- task contract (goal, inputs, outputs, interfaces, dependencies, acceptance, tests);
- role contract for the assigned agent;
- the relevant architecture sections;
- the relevant facts;
- recent failures and open design issues.

## Outputs
- The task's declared outputs exist and build.
- The task's declared tests pass.
- `PROJECT_STATE.json`: task `DONE` with evidence, or `FAILED` with a
  reproduction.

## Preconditions
- Gate G3 is `PASS` (the plan was reviewed).
- The task is `READY` (all dependencies `DONE`).

## Procedure
1. Read the whole context bundle first.
2. Read the **shared compiler properties** in your procedure and the
   **cross-project defect priors** in your request, and treat both as
   *hypotheses to check against this code*. They are what the properties of a
   working compiler are, and what has broken in other projects — not findings
   about your code. Specifically: they are **never** a reason to change this
   task's contract. If a prior looks like it describes a real defect here,
   verify it, and if it is real and outside your task, route it by
   [design issue or repair](design-issue-or-repair.md) (usually an adjacent fix or `remaining_work`,
   not a design issue); do not widen your own acceptance to cover it or narrow
   it to avoid it.
3. Write a local execution plan with concrete steps and the exact commands to
   validate them.
4. Inspect the current implementation and diagnostic architecture checks.
   Use the module the contract declares as a responsibility guide, not as a
   reason to reject working code over an incomplete path declaration.
   Keep the full scan, classification and implementation-by-class procedure.
   Missing path declarations or coverage rows need record supplementation,
   not a design issue or a rewrite of working code. Raise a design issue only
   when the fix must change a declared contract ([design issue or repair](design-issue-or-repair.md)).
5. **When the task is a depth increment** (tagged `depth-lane`, or named by a
   level of a declared `depth_components` ladder), its deliverable is not only
   the code. It is:
   - the implementation, plus
   - the level's **already declared** `behaviour` property, now passing: the
     plan declares every level's `property` and its `witness` before the review
     (that is what makes a level reviewable), so your job is to make the
     declared command real and green — **not** to add a contract entry, plus
   - the **witness** command, now *failing*: write the deliberately degraded
     variant the contract names, disable the mechanism, and show the check
     catches it.

   The level names the gate it comes due at. **Gate G5 blocks on the levels due
   at G5**, so an unreached one holds the phase even when every task is `DONE`;
   a level the contract puts at `required_by: "G7"` or `"G9"` is deferred out of
   G5's blocking set and is owed by the integration or optimization phase
   instead. Gate G5's checks (`gates`, or `workflow_gates`) name the levels
   still missing.

   Then run `architecture-check --run` and confirm the record shows the
   property passing *and* the witness failing. A property whose witness also
   passes is recorded as vacuous and the level is not reached — correctly, because
   a check that cannot fail has not been shown to check anything. Write the
   witness first if that is easier: a check you cannot make fail is a check you
   have not understood.

   **Do not hand-edit `ARCHITECTURE_CONSTRAINTS.json`.** `contract_digest` is
   taken over the whole file, so adding, retiering or renaming an entry breaks
   the review that approved the contract and gate G3 blocks every edge back
   into implementation. If the level you were given has no declared property,
   or the declared property is wrong, that is a defect in the plan: raise a
   `DesignIssue`. A path that must move is `remap-path` (step 6). Neither is
   something to fix by editing the contract in place.
6. Run the **declared verification**, not just the task's own tests:
   `workflow_architecture` with `action=run` (CLI `architecture-check --run`)
   executes the declared stage / IR / CFG / allocation tests and records them —
   the architecture gate reads that record, so re-run it whenever a declared test,
   a declared implementation module or the contract changes.  A `behaviour` entry marked `advisory` is maturity,
   not a defect: it is recorded and handed to the optimization phase, so do not
   treat it as a failure and do not "fix" it by weakening the declaration.

   **Changing the contract is not free.** It was reviewed, and gate G3 is
   required on every edge back into `IMPLEMENTATION`, so an edit that moves the
   contract away from what the review approved makes G3 fail until the plan is
   reviewed again. Two roads, and the right one depends on what is actually
   changing:
   - **a path only** — a module or test should live somewhere else, or carry a
     better name: `remap-path --from <old> --to <new> --reason <why>`
     (`workflow_remap_path`). The engine performs the substitution everywhere
     the path appears, including inside `behaviour` commands and witnesses,
     records it as a `Decision`, and the review stays bound. Do not hand-edit
     the paths: a half-done rename reads as a semantic change and will block.
   - **anything else** — a different symbol, a weakened limit, a dropped or
     retiered property, a responsibility that moved: that is a design defect in
     the plan. Raise a `DesignIssue` with the evidence and let the replan reset
     the affected contracts. Quietly re-declaring it is the one thing this gate
     exists to stop.
7. Build.
8. Run the task's declared tests. Add focused tests for new behaviour.
9. If everything passes: `compiler_agent complete --id <id> --evidence ...`.
10. If it fails: minimise the failure, then either retry locally
   (`compiler_agent fail` → debugging). A defect in someone else's delivered
   code is an adjacent fix or `remaining_work`; only a contract that must
   change is a design issue ([design issue or repair](design-issue-or-repair.md)).
11. If you are out of hypotheses, report the failure with the failing
   reproduction and stop retrying. Without anything more, the manager
   delegates the debug hand-off after two verified failures, and a
   `DebugReport` names the first incorrect stage.
   Asking for the hand-off earlier is a **last resort**, not a way to pass on
   a hard task: hard is not stuck, and while you still have a hypothesis to
   test, test it yourself. Only when you have a **minimal reproduction that
   fails** and have tested **at least two** hypotheses against it, file
   `FAILED` with a `debug_request` (the bounded command, its non-zero exit,
   what it printed, each ruled-out hypothesis with the command that tested it
   and what it showed, the stage you suspect). Anything less is refused. The
   hand-off is then armed at once, the debug agent starts from your
   reproduction and skips what you excluded, and the attempt still counts as
   failed. A `LOCAL_FIX` comes back as a task contract (already executed on a
   disposable copy, with a patch and the command/result that verified it —
   apply it and run the **full**
   declared verification, the scratch run was only the minimised reproduction)
   or let a `DESIGN_ISSUE` go to replanning. An `unverified` fix is a
   hypothesis: test it before you build on it.

## Running commands

A command that never returns is the one failure that leaves no report: the
harness sees a worker that has gone silent, declares it lost, and the attempt
ends with nothing filed (a reduction task's partial work hung its own new test,
and the attempt died that way).

- **Bound every foreground command** with `timeout <n> ...`.  You do not
  estimate `n` from the work: it is set by the harness's inactivity window —
  a worker silent for ten minutes is treated as lost — so every foreground
  command stays under eight minutes.  Work that needs longer is split (one test
  file, one case at a time) or runs in the background printing progress.
- **Run what you just wrote alone first**, with a short bound
  (`timeout 120 python3 -m pytest <new test file> -x -q`): new code is where a
  hang is.  Only then the declared suite, bounded too.
- **Do not run the full tier while iterating.** The affected subset while you
  work, the default tier once at wrap-up, the full tier only when your
  acceptance names it. A long battery other workers also run is the slowest
  thing on the host; never start it to "be safe".
- **A timeout is a finding, not a retry.**  Exit 124 (or 143) means it did not
  return; record the command and the exit.  Find where it hangs instead of
  re-running it unchanged: `-o faulthandler_timeout=<s>` makes pytest print
  every thread's stack once a test runs past `<s>` seconds, which names the
  looping line.
- **Compile per kernel and specialization key, never per case.**  A sweep
  first collects the distinct keys (source digest, compile-time parameter
  values, argument dtypes, compile options, compiler revision — never a shape
  or the grid), compiles each once into the shared on-disk cache, then runs
  every case against its cached artifact.  Its report states the compile
  count; it equals the number of distinct keys, and a warm re-run compiles
  nothing (`MECH-COMPILE-ONCE-PER-SPECIALIZATION`).
- **Never end a working period with a known hang on the tree** unrecorded:
  fix it, revert it, or name it in your report — the next attempt starts on
  this tree.

## Validation

Only implementation defects consume coding failures. Report missing tests with
`failure_kind: verification` and missing records with `failure_kind: bookkeeping`.
Per-item refs, coverage rows, declared paths, a new diff and process records are
advisory; supplement them without rewriting working features. The full input
execution and comparison remain required before correctness is complete.
- The acceptance criteria are demonstrated by the recorded evidence.
- Every file the task created or changed sits in the declared module that owns
  its responsibility; no module was added at the repository root, and nothing
  undeclared was created to make room for the work.
- An **optional optimization pass** the task lands is one module with all five
  of its deliverables: the transformation, its own independent enable/disable
  switch, its trace counter, the profitability decision that is able to refuse
  it, and the A-B delta account on the declared workload. The switch and the
  counter are part of the task, not follow-up work: without them the pass
  cannot be measured alone or attributed.
- An **emission** module the task touches calls no instruction selection, no
  allocation, no scheduling and no cost model — one emission function per IR
  operation, and the fine granularity is the point. A packed or fused emission
  is allowed, and the fine-grained path it falls back to must keep working —
  the optimization round that records the fastpath names that path on its
  bundle (`optimize --stage fastpath --fallback ...`), so there is nothing to
  add to the contract here. Removing or bypassing the fine-grained path is a
  `DesignIssue`.
- An **analysis** the task touches keeps its declared invalidation protocol: a
  pass that mutates the IR updates or invalidates each analysis it touches, and
  nothing reads one that was neither.
- No previously passing case regressed.
- No operator name, kernel name or benchmark name appears in the compiler; every
  operator using the same language features shares one code path.
- A seeded repair batch (`repair-round-N`) is the exception to "every operator
  using the same language features shares one code path" (not to the name
  rule): its done is its case set passing with the round's DONE batches still
  passing (see "Batch by failure class").

## Ending a working period

An attempt is a bounded working period, not the whole run: the launcher may end it
at any budget boundary (and the next one starts a **new session**).  So never end a
period with unlanded work -- commit the change, or, when it must stay unfinished,
record what is in flight and why (a `WIP` commit, or a line in
`docs/compiler-agent/PROGRESS.md`).  Anything that exists only in this conversation
is lost; anything in the repository survives and is left, with its path, in the
stop snapshot for the next attempt.  If you end the period deliberately,
record it with `handoff --id <id> --reason ...`, **not** `fail`: a budget
boundary is not a defect, and `fail` consumes the coding-failure and debug
budgets and feeds the stall counters — a run that rotates its attempt would look
like a run that keeps failing.

**Work the card in order.** Read the card's Objective and Not here first: do
what it owns, leave what it names as someone else's. Satisfy the acceptance
lines one at a time and commit after each, so finished work survives the
session. (An older plan may still list `Step k (Sxx)` steps; work those in order
the same way.) If the task does not fit the attempt, `handoff` naming the
acceptance lines done: the next attempt starts at the first one not done.

## Failure conditions
- A declared contract that must change → report it in your own `task-report`:
  outcome `DESIGN_ISSUE` with the `design_issue` block **including
  `contract_change`** (goes to replanning once the report closes your
  attempt). Everything else is an adjacent fix or `remaining_work`
  ([design issue or repair](design-issue-or-repair.md)). Never run `compiler_agent issue`
  yourself — the engine refuses it while your attempt is open. Do not patch
  around the defect.
- Repeated failure with no new hypothesis → report it for the debug hand-off
  (the manager delegates it) instead of retrying the same change.
- An operator name branch, a hardcoded result, or a whole-kernel template →
  reject it and generalise the language feature instead -- in a seeded repair
  batch too (a narrow fix is allowed there; a name branch never is).
- Missing input → report it; do not invent the input.

## Batch by failure class

A seeded repair batch (`repair-round-N`) owns a **case set**: the operators
listed under its entry in `docs/compiler-agent/REPAIR_SETS/round-N.json` —
every failing operator whose first blocker is in the batch's class(es). It owns
those operators **end to end**: once the first blocker is fixed, the class
behind it is still yours, and the one behind that. The batch is complete when
every operator in the set passes on a targeted rerun; a class count reaching
zero while the operators still fail is not done, because the census would then
see one layer per round. How you make the set pass is your call: the workflow
does not police a narrow fix that serves only the set -- but never a branch on
an operator, kernel or benchmark name (the contract's
`no-operator-name-dispatch` check still runs). Cite the run
output of the rerun as the task's evidence.

**A batch with several classes is one stage's worth of work.** The engine
packs the classes failing at the same first incorrect stage into one batch so
that one worker reads that stage's code once. Read it once, fix the classes in
turn, and check them together on one rerun of the set rather than one rerun
per class.

**Start the rerun before you read.** Your first action is the targeted rerun of
the set, started in the background; read the code, the census entry and the
previous report while it runs, and diagnose from its output. The rerun and the
orientation overlap instead of queueing.

**A seeded batch reruns only what it names.** Rerun the batch's case set and
the dev set (`DEV_SET.json`, when the goal cites it) — never the full corpus;
the round's `re-census` task does that once, after every batch. **Keep the
round's earlier batches passing:** rerun, with your set, the operators of every
batch in the round's set file whose task is DONE (they passed when it closed);
one your change broke is yours to fix back before you close. A regression
outside the round's sets does not block your close: list it in the report (the
engine marks it `regressed` in the next round's set file). **A defect an
earlier batch already fixed is fixed** — read its change and reuse it rather
than writing a second fix for the same deep blocker. If the set does not pass in one
attempt, `handoff` the task naming the operators still failing: the next
attempt starts from your report, and a hand-off does not spend the failure
budget.

A batch whose operators have no classified blocker triages each one while
fixing it. A `(residue)` batch is the round after the two case-by-case rounds: it owns
every failure left in the corpus, however many — fix them all in this one task,
handing off as often as it takes. What its re-census still finds becomes the next
residue batch, so a failure left behind comes back. Never record a full-scope census
from a repair batch: only the round's re-census seeds the next round.

A batch whose census named no operators (a single-label census) has no case
set; it is still bound to its class: complete when the class's failure count
is zero on the rerun.

**The unclassified bucket is not a class.** A failure in `unclassified`,
`unknown`, `other` or `misc` is a failure no general fix is aimed at, so it
cannot be batched: it has to be triaged into a real class first. A census whose
unclassified bucket is non-empty must declare `unclassified_bound` and
`unclassified_reason` — what fraction the project is willing not to have
generalised yet, and why — and the census is invalid past its own bound. The
workflow does not pick that number.

**This is checked where the claim is made.** A `feature-class` batch's
acceptance is a count, and the count comes from the census, so the engine
**refuses to complete** the batch when `FAILURE_CENSUS.json` is absent, does
not hold (a bucket with no declared bound, a bucket over its own bound, or
classes that do not partition the total), was never **bound** to the run output
it was computed from, or has moved since that binding. Validate it yourself
first (`failure-census --file FAILURE_CENSUS.json`, read-only) and bind it with
`--record` rather than discovering it at the close. Re-censusing after your
batch means re-recording the binding — which is the point: a count bound to an
artifact that moved is a count about a different run. The measurement and the thing measured used to be
the same self-authored artifact: one real run closed its coverage work with 102
of 115 core failures in an unclassified bucket and a census that called itself
valid.

**A class batch does not substitute for a depth increment.** They are different
lanes and the engine schedules them separately: closing a failure class makes
the existing paths handle more inputs, while a depth rung makes a component
able to do something it could not do at all. A run that only ever batches
classes converges to broad and thin — every case green, every component
minimal. If a depth lane is unfinished while your coverage task completes, the
engine records a deferral against it, and three deferrals is an escalation.

## Artifacts modified
- The task's declared output files.
- Tests for the new behaviour.
- `docs/compiler-agent/PROJECT_STATE.json` (task status, evidence)
