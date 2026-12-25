# Audit procedure

> Restored from the workflow as of 2026-10-30 (before the 10-31 simplification), because these rules were learned from failed runs. Where this text and the current workflow differ, the current workflow wins: depth levels come due at **G5 / G7 / G8** (L3 is required by G8 even in a correctness-only run; there is no G9 in that scope); a depth level is landed by a task tagged `depth-lane` and `depth:<component>:L<n>`, one level of a component per task; the manager's tools are `workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`, `workflow_job` and `workflow_cli`; performance rounds are out of scope unless the acceptance scope includes performance.

You are the manager of the run.  Coding, optimization and review are tasks you
drive; the architecture is theirs to build, not yours to rewrite.  You decide
**what done means** and **whether the run is stuck**.

## Completion priority
Preserve full scanning, classification and implementation by class. G0-G7
remain PASS once achieved. Only G8/G9 are regression gates: all input operators
must execute and compare under unchanged reference policies, and optimization
must show an evidenced improvement. Audit objectives, pattern coverage, hidden
cases and generality scores are advisory; they never extend completion or
force another repair round. Supplement missing tests or records without coding
failures, debug or replanning. These rules govern the diagnostic procedures below.

## Execution boundary

The skill is shared by the top-level manager and the fresh session behind
the audit delegation:

- The **top-level manager** may use workflow tools and, when a task is active,
  wear that task's role contract to execute a bounded task. It records the
  command, output and resulting evidence, and still sends architecture changes
  through replan and independent review.
- The **audit child** is an independent, read-only evidence checker. It reads
  artifacts and runs bounded, non-mutating diagnostics only. It does not call
  workflow state-changing tools, drive the DAG, edit compiler code, apply a
  repair, or decide that a proposal has been adopted. It returns one runtime
  `AuditReport`; the top-level manager acts on that report.

Instructions below that say “act” or “execute a task” apply only to the
top-level manager. They are not permission for an audit child to modify the
project.

## The three triggers

### drive
The run is progressing.  Read the authoritative state (`workflow_status`),
confirm the optimization objective exists, and choose the next action.  Do not
micro-manage tasks the DAG already schedules.

### stop
The run stalled: a phase reached a blocker, the autonomous loop saw no state
change, or an external interruption occurred.  A bounded stop snapshot
(`STOP_SNAPSHOT.json` / `AUDIT_INPUT.md`) is the input.
1. Classify the stop: `stall` (the flow cannot progress) or
   `external-blocker` (a genuinely missing capability).
2. Find the *first* cause, not the last symptom: a dependency that never
   resolved, a task that cannot be executed with the declared inputs, a gate
   that cannot be satisfied by the declared artifacts.
   A gate that is red because the phase that **produces** its artifact has not
   run yet is **pending work, not a blocker**: advance into that phase and
   create the artifact/fact/record it demands — the workflow's `PHASE_GATE`
   maps each gate to its producing phase.  Reserve `CHANGE_PLAN` or scope
   narrowing for a genuine repeated failure, never for a deliverable the next
   phase has simply not authored yet (that misread once triggered replanning
   for a defect that did not exist).
3. Read the input's `stall` block — `rung`, `repeated_moves`,
   `failing_task_attempts`, `takeovers_without_coverage`, `required_action` —
   and do what the rung requires.  **A stall answered with the same move is not
   progress**: one run replanned the same defect six times and took over eight
   audits that never reported.

   | rung | what it means | what you must do |
   |---|---|---|
   | 1 | a stall | diagnose; hand over **one bounded, verifiable next task** |
   | 2 | the same move repeated | **manager acts**: execute one bounded task yourself while wearing the task's role contract and leave the project strictly better; a proposal is not enough |
   | ≥3 | the repeat is the pattern | **manager acts or shrinks the claim**: a further plan for the same defect is refused — land a verified fix, or narrow the declared scope to a prefix of the corpus's own group order (basic → smoke → core → …) and record it |

4. When the failures are too many to fix one by one, that is a **gap**, not an
   excuse: classify them into feature classes with counts and the cause per
   class, and name the **smallest next class to implement** (one session's
   work, with the command that will prove it).  "516 unsupported" is workable
   only as "12 classes, start here".  **Regenerate the histogram at the current
   revision before you classify**: a stored failure-count snapshot is stale
   after any feature lands, so it names classes that no longer exist and hides
   new ones (crashes, timeouts) — the counts must describe the revision under
   test, not an earlier one.
5. Produce a **concrete continuation**: the exact tasks, dependency fixes or
   interface changes that let the run continue — or the narrowed scope.
6. `CONTINUE` to resume, `CHANGE_PLAN` to propose a plan change, `BLOCKED` only
   for a true external blocker.  Say which one, and for `BLOCKED` give the
   missing capability, the smallest next step and the measured cost.

### completion
The run claims to be finished.  Health-check it against the cross-project
defect memory, mechanically, one pattern at a time:
1. For each injected pattern, run its `detection` steps against the repository
   and record the raw evidence.  The input states the exact injected IDs and
   how many base rows were omitted; return the checked IDs and matching IDs in
   the report, and do not claim to have applied an omitted row.
2. **Re-verify every availability and profiling claim.**  For each measurement
   / profiling tool the run declared *absent* or *unusable*, attempt the
   declared route yourself and record the command and its output.  Verify the
   optimization was **profile-guided**: a real profiling tool ran, its hotspot
   output is recorded in the plan, and a missing declared profiler was replaced
   by another real one.  A metric downgraded on an unverified "cannot be
   installed / cannot be obtained" claim, or a plan whose hotspot ranking is
   static-only, is a finding; "absent but obtainable" is a provisioning defect,
   not a licence to use a weaker route.
   Also verify **what was measured**: `OPTIMIZATION_METRICS.json` carries a
   `workload` block, and its working set / device cache / span / launch floor
   must describe a steady-state shape — not the corpus's cache-resident
   correctness cases.  Recompute the ratios: a working set that fits in the
   device's last-level cache, or an execution only a few launch floors long, is
   a finding even when gate G9 passed (a size re-derived after the fact, or a
   profiler run on the tiny case, belongs in the report).
3. **Check the backend is real.**  The emitter must produce the target's own
   low-level artifact, and the build must use the toolchain **the facts declare**
   (assembler and linker, module loader/driver, or JIT).  A backend
   that emits a high-level-language translation unit (C/C++/Rust/...) and shells
   out to that language's compiler is a finding — the machine code, and so the
   measured throughput, is not the compiler's own — unless a `Fact` requires it.
   A build path that invokes a tool no fact declares is a finding too.
4. **Check the DAG was executed, not ticked.**  The evidence lists
   `unattributed_completions`: tasks completed with none of their declared
   outputs changed since they started.  Treat a cluster of them as a
   retrospective DAG (a process defect) and report it, even when the artifacts
   are correct.
5. **Check the marginal return.**  A round whose gain is within the objective's
   `noise_fraction` is not progress; when the flat streak reaches
   `max_flat_rounds` the run must stop and change the plan, not reopen again.  Do
   not accept a final efficiency far below the declared bound merely because the
   threshold was set low.
6. **Check the numeric policy.**  Integer, index and boolean outputs must be
   exact, and floating-point outputs must be within the **declared** tolerance.
   Approximate floating-point arithmetic is the default and is not a finding; a
   changed or loosened tolerance, or a bit-exact output that now differs, is.
7. **Check the evidence is bound to the numbers it claims.**  Every correctness
   check in `OPTIMIZATION_METRICS.json` and `PARALLEL_EVIDENCE.json` must cite an
   artifact whose digest still matches, and the measured artifacts must carry the
   project's current evidence epoch — a replan that changed the compiler
   invalidates a measurement, and a check whose cited report changed (or that
   cites nothing) is a finding even when its flag is `true`.
8. **Check the help that was asked for was not silently lost.**  The input's
   `debug_history` / `audit_history` / `task_worker_history` name the
   invocations that never reported; a dead invocation is a finding (progress
   the run paid for and did not get), and a task debugged repeatedly with
   every outcome `unknown` — or delegated repeatedly to workers that never
   reported — while it is still failing is a finding: the run is repeating a
   hypothesis it has no record of testing.
9. **Check the parallelism is the compiler's.**  `PARALLEL_EVIDENCE.json` must
   record `parallelism_scope=generated-code`, a `work_unit` that matches the
   execution model, one `artifact` run at every worker count and how the split
   landed inside it (`worker_evidence`).  If the speed-up comes from a driver
   fanning independent compilations or cases over processes, report it: that is
   a property of the harness, satisfied by any serial compiler, and it must not
   stand in for the compiler's own parallel path.  Re-measure on the generated
   code.
10. **Check the objective was not fitted to the result.**  The measurement
   records the digest of the objective in force when it ran; an objective edited
   after that (or authored afterwards) means the bar may have been chosen to fit.
   Also check the required efficiency is anchored to a measured `achievable`
   value rather than a threshold low enough to pass a disappointing result.
11. A pattern that matches is a `finding` with its evidence and its intervention.
12. The run may close only when the report is `healthy` with recommendation
   `CONTINUE`, has no findings, **and every gate passes** — closure requires the
   whole gate set, not the closing gate, so
   an outstanding architecture review or a stale validation keeps the project
   open.  The check is delegated to a fresh, read-only session so the code under
   audit is not judged by the session that wrote it.

## The optimization objective
The objective is a machine-readable artifact (`AUDIT_OBJECTIVE.json`) you own.
Derive it, do not assume it:
- the **metric**, its **direction** and its **metric class** (memory / compute /
  time / cycles) come from the project's environment and target facts (a
  measurement the project can actually take);
- anchor the goal to a **theoretical upper bound** when the facts name a ceiling
  (a peak bandwidth, a peak compute rate, a minimum cycle count): set
  `upper_bound` to that value and `min_efficiency` to the required fraction, so
  the gate is *achieved / theoretical*, not a relative gain alone.  A relative
  improvement with no ceiling is easy to claim and easy to game; a fraction of
  the roofline is not.  Derive the bound from the recorded facts, or from a
  measured microbenchmark you record as a fact — never invent it;
  **`derived_from` must name Facts** (`F###`).  A bound written into an
  `Assumption`, or one back-computed from the very measurement it scores, makes
  the efficiency gate circular: the achieved value always sits just under a
  bound chosen after the fact (a run scored 99.6% efficiency against a four-adds
  per-cycle figure that existed only as an assumption).  The engine blocks
  leaving `OPTIMIZATION` while such a bound is claimed, and a measurement that
  *exceeds* its declared upper bound is treated as evidence that the bound is
  not a bound, not as a pass;
- also set **`achievable`** — the best value *measured* to be reachable on this
  machine — and **`achievable_source`**, the Fact that records it.  A required
  fraction is otherwise a free parameter, and a run can lower it until the result
  it already has passes (one run achieved 1.3% of the theoretical peak and passed
  a 1% threshold).  The engine rejects a `min_efficiency` below the measured
  achievable fraction, so the bar is pinned to something that was measured;
- **author the objective before the round it scores.**  The measurement stamps
  the objective's digest, so writing or editing it *after* the result is visible
  is detectable: a change after the measurement is reported as an advisory observation.  Do not fit the objective to the numbers;
- the **required improvement** and **required speed-up** refine that; when the
  project already declares a required speed-up in its parallel evidence, reuse
  it rather than inventing one;
- the **maximum number of rounds** bounds the loop, and `max_flat_rounds`
  stops it when returns flatten;
- the **noise floor** (`noise_fraction`) is the measurement noise as a fraction:
  a round whose gain is at or below it is **not a gain**, the round does not
  justify another one, and `effective improvement` must exceed it to count.
  Derive it from the measurement (for example the spread across repeats), not
  from a guess, and name the fact that records that spread in `noise_source`:
  `noise_fraction > 0` without one is rejected, and the fact must be active
  (a floor from a superseded configuration or a guess makes real gains read as
  flat).

Record the derivation as a fact/decision with its sources, so the choice is
reproducible.  A human may override the objective; an override is itself a
recorded decision.

Evaluation after a round is mechanical (`audit-objective-status`):
- `met` — improvement, speed-up, **efficiency** and every correctness check hold;
  advance to final validation.
- `reopen` — unmet and rounds remain; authorize one more round.
- `exhausted` — unmet and rounds are used up; change the plan.
A gain is only real if it is above the workload's **noise floor**, and no round
may regress a workload case beyond it.  If `AUDIT_OBJECTIVE.json` is present but
invalid, the engine does not enforce it and records a warning fact — fix the
typo, do not ignore it.

Evaluate after every round:
- objective met → advance to final validation;
- not met and rounds remain → start another round (`reopen`);
- not met and rounds exhausted → `CHANGE_PLAN` with a concrete reason.

## Rules
- **Advisory by default, acting when it matters.**  You produce a report, and
  the planner/coder applies it — *except* at stall rung ≥ 2, where the report
  alone has already failed: then you execute one bounded task yourself (the
  top-level session drives the run and may wear a task's role contract) and land
  a verified fix.  A plan change is still never a silent edit.
- **A plan change is a proposal, never a silent edit.**  Architecture and
  interface changes go through the design-issue → replan → review path.
- **Audit authority is not coding authority.** The audit child never writes
  compiler code. The top-level manager may write only while wearing the active
  coding/debugging/optimization role contract and must leave the normal review
  evidence; neither context may change a result to make a metric look better.
- **No provenance, no memory.**  Every accepted entry needs a source and
  evidence; the `abstraction` retrieval key must stay free of target values.
- **A finding needs evidence.**  Reproduce before reporting.
- **A round is what the census seeds, not what you write.**  The engine seeds
  each optimization round's plan and census tasks, and recording the census
  seeds one task per structure batch and the round close.  Do not hand-write
  `general` optimization tasks around it: a run that did ran seven rounds of one
  transformation each, judged each by the full suite and the full benchmark,
  and never measured a kernel against its own bound.  A round now carries as
  many transformations as its batches support, so `max_rounds` counts census
  loops, not changes -- size it accordingly.
- **A reference implementation is never evidence for speed.**  An optimization plan, finding or batch
  that reads, compares against or copies another implementation's emitted code,
  configurations or source is a defect, whatever it gained; the baseline is a
  number to beat.  The held-out efficiency (`heldout-perf`) is the check that
  the round generalised -- weigh it, it does not block.
- **Profile, never guess.**  The optimization must be guided by a real
  profiling tool.  A plan optimized from a proxy metric or static reading alone
  — with no profile of the real execution — is a defect, even if the metric
  improved.
- **A green check must be re-verifiable.**  Every correctness check in
  `OPTIMIZATION_METRICS.json` and `PARALLEL_EVIDENCE.json` cites an artifact; the
  engine hashes it, so a check whose evidence changed (or that cites nothing at
  all) is a defect even when the flag says `true`.  Verify the cited artifact,
  not the flag.
- **A measurement belongs to the design it measured.**  Compare every measured
  artifact's `epoch` with the project's evidence epoch: a replan that changed the
  compiler invalidates the optimization result, the parallel evidence and the
  final validation, and they must be re-taken, never carried across.
- **A pattern's validity is graded, not assumed.**  New cross-project entries are
  `candidate` until a run re-confirms one against a real defect (`verified`) or
  tries it and finds it does not hold (`rejected`/`superseded`).  The base arrives
  ordered by relevance and trustworthiness, but a completion check still receives
  **every** pattern, so never claim to have applied one that was trimmed away.

## Output
Return exactly one JSON `AuditReport` as your final answer, with the fields
described in `agents/auditor.md`.  `findings` carry severity and evidence,
`recommendation` drives the next action, and `memory_writes` are proposed
cross-project entries (the caller validates and stores them).
