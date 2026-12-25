---
name: debugging
description: Use when the manager explicitly delegated last-resort diagnosis for one task. Provide last-resort independent diagnosis explicitly requested by the manager, identifying the first incorrect declared pipeline stage with a bounded reproduction and verified evidence; do not repair the project tree.
---

# debugging

## Purpose
Localise a failure to the earliest wrong stage before changing anything.

## Inputs
- The failing task and its reproduction command.
- The declared pipeline stages and their interfaces.
- The stage dumps the build produces — the per-stage dump hook of the module
  that owns the **compilation driver**.  If no declared module owns it, the
  dumps this phase is built around do not exist: that is a `DesignIssue`
  about the plan, not something to reconstruct by hand per failure.

## Outputs
- The invocation's `DebugReport`, or its diagnostic `TaskReport` when supplied,
  naming the first incorrect stage and observed evidence.
- Either a `LOCAL_FIX` routed back to coding, or a `DESIGN_ISSUE` routed to
  replanning.
- Relevant injected pattern IDs and evidence for the existing report/memory path.

## Inputs are bounded
You are handed a bounded debug package, never the coding agent's conversation:
the task contract, the reproduction, the declared stage artifacts, the relevant
facts, the recent changes, the hypotheses already tried, and the curated memory
of earlier failures. The memory is a prior, not proof: reproduce and re-walk the
stages before you blame one. The request lists the exact injected IDs; cite only
those IDs in `source_patterns`, and treat omitted rows as unavailable.

## Preconditions
- The manager explicitly requests independent diagnosis for a concrete question.
  Current coding normally continues its own reproduction, analysis, repair and
  local testing. A compilation/build error, generated-program runtime error or
  wrong result is a compiler correctness defect, not an automatic debug trigger.
- Use the available reproduction, attempted hypotheses, diagnostics and saved
  work. There is no fixed number of failures or hypotheses that requires a
  handoff. Difficulty, duration and missing report metadata do not suffice.
- For a formal handoff, the original coding execution has ended and its work is
  saved. Do not race an active coder, take its writer ownership or assume its
  native session can later resume. A new coder receives your diagnosis and the
  retained work on the same logical task.
- Follow the actual invocation/report contract. A dedicated debug invocation
  uses DebugReport; a manager-authored diagnostic TaskInput uses its TaskReport.
  Do not change task status or force a DEBUGGING transition to enter this skill.
  A demonstrated contract defect (a declared contract must change) can take
  the DesignIssue path directly.

## Procedure
1. **Reproduce** deterministically; record the exact command and inputs.
2. **Choose the reproduction scope.** Minimise when execution cost or an
   unclear cause justifies it, preserving the failing semantics. If reduction
   removes the failure, retain the original case; do not infer a second defect.
   A cheap, clear case can be debugged directly. There is no mandatory sequence
   of reproduction, window and census runs.
3. **Walk the pipeline in order.** Use the project's **declared** pipeline
   (the stages named in the plan / architecture), never a fixed list: a target
   that spans a host axis and a device axis has host, device and launch stages
   to localise against, and a stage list that omits one mis-attributes the
   failure. If the plan does not declare the stages, that is a planning defect,
   not a licence to invent one. For each stage, compare the last correct
   representation with the first incorrect one. The first mismatch is the
   failing stage; later mismatches are consequences.
4. **Classify**:
   - a bug in delivered code, in any stage or file, whose fix keeps every
     declared contract → `LOCAL_FIX` (most defects are this);
   - the declared producer/consumer contracts disagree, so one of them must
     change → interface defect → `DESIGN_ISSUE`;
   - a stage cannot express what an earlier stage must hand it, by its declared
     contract → architecture defect → `DESIGN_ISSUE`.
   A `DESIGN_ISSUE` names the contract text that changes (`contract_change`);
   see [design issue or repair](../coding/references/design-issue-or-repair.md).
5. **Test the causal hypothesis** on a disposable copy. If a targeted change
   leaves the failure, revisit the evidence and hypothesis: the patch may be
   wrong, the cause may be elsewhere, or more than one defect may remain. Do
   not infer an earlier cause from a failed patch alone.
6. **Verify the fix.** For a candidate `LOCAL_FIX`, apply it to a **disposable
   copy** of the project (`cp -a` to a `/tmp` directory, or a detached
   worktree — never the project tree), run the minimised reproduction there
   **under a bound** (prefix a timeout, e.g. `timeout 300 …`), and capture the
   exact command and the observed passing result. A candidate that does not
   make the reproduction pass is not a fix, and if the copy cannot be made to
   pass, the cause or the fix is wrong — go back to step 3.
7. Produce the regression test that would have caught it.
8. Submit the invocation's report through its existing report tool, retaining
   diagnosis, local verification and any proven design issue.

## Rules
- Never fix the emitter / last stage to compensate for an upstream defect.
- Never localise against a fixed stage list that is not the project's declared
  pipeline.
- Never loosen a tolerance to hide a structural error.
- Never special-case an operator, kernel or benchmark name.
- **Never modify the project tree.**  Verification happens in a disposable
  copy; the coder owns the change and first reruns the failing and affected
  cases. Batch convergence or final acceptance requires the current full input
  verification. A minimised reproduction passing does not grant G8 or require
  an immediate all-operator scan after every diagnostic change.
- **Bound every command you run.**  A reproduction that never returns is a
  **failed** verification, not a pass: run it under a timeout, record the
  non-returning result, and leave the fix `unverified`.  An unbounded probe can
  hang the whole attempt and leave no report at all. Respect the supplied
  invocation/runtime limits and use an explicit timeout for each command; do
  not infer a universal native inactivity limit from a prior experiment. When the
  defect *is* a hang, `-o faulthandler_timeout=<s>` makes pytest print every
  thread's stack past `<s>` seconds — the looping line is the localisation.
- A `LOCAL_FIX` you could not execute and observe to work is a **hypothesis**:
  set `fix_status: unverified`, give the command that would test it, and do not
  return it as a fix.  Only a `verified` status with a command and an observed
  passing result counts (the engine re-checks this from the evidence, so a bare
  claim is ignored).
- Exact outputs are exact.
- **Say whether the fix was adopted.**  The caller records the outcome:
  `--accepted` when it applied the fix, `--rejected` when it considered and did
  not, neither when it does not know yet.  A debug invocation that never
  reported is closed as an error (an *orphan*) instead of looking like it is
  still running, and the per-task ledger (how often a task was debugged, what
  was concluded, what was adopted) is what lets the run stop repeating a
  hypothesis that already failed.

## Selecting quick regression cases

Recheck the concrete failing cases, then select related regression cases from the
semantics changed by the fix: affected operations, shapes, numeric boundaries and
interactions. Reuse a project-maintained small suite when it fits. Record the scope
and observed results within the same task; no workflow-generated feature-pair set
is required. A quick subset helps iteration but never replaces the full declared
input scan and comparison required for acceptance. Reuse the project's existing
runner and tools; do not invent a new test platform. Keep partial scope explicit,
and reuse current full evidence when inputs, program and required bindings have
not changed.

The next coder follows its actual task scope. An assigned formal full validation
still executes the complete prepared manifest; local iteration is not permission
to shrink that assignment or treat a subset as current full correctness.

## Validation
- The report names one first incorrect stage.
- A `LOCAL_FIX`'s `fix_status: verified` is backed by a command and an observed
  passing result on a disposable copy.
- The fix, once applied, makes the reproduction pass and keeps regressions
  passing.

## Failure conditions
- The cause is external (a broken host tool) → record it as an environment
  blocker with evidence; do not patch around it.

## Artifacts delivered
- The invocation's DebugReport or TaskReport with diagnosis and execution proof.
- A proposed regression test and candidate patch, exercised only in a disposable
  copy. The coder applies project changes and records subsequent verification.
- Referenced reproduction and prior-hypothesis artifacts for the next coder;
  preserve current work instead of reconstructing a previous conversation.

Submit through the existing report tool; the engine persists task/design state.
Do not hand-edit PROJECT_STATE.json, rebind a task, reset logical repair slots or
create another attack group because the failed stage changed.

For optional differential campaigns, select cases from the declared API and
current failure hypotheses within the manager's budget. Record generator,
reference, case identities, seed and outcomes through fuzz-campaign. Do not read
held-out inputs to choose cases. Investigate observed mismatches and conflicting
coverage claims; extra campaign coverage is not a full-input acceptance gate.
