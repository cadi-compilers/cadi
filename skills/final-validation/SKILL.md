---
name: final-validation
description: >-
  At repair-batch closure or final acceptance, bind complete validation to the
  current compiler and inputs: every operator is generated, built on the target,
  executed on the target runtime, and
  compared against its original reference and declared policy. The project's
  acceptance scope selects completion gates; earlier milestones retain PASS.
  Use when a repair batch closes or the run reaches final acceptance.
---

# Full input validation

Use this skill for an explicitly assigned full regression, a converged repair
batch or final acceptance; do not invoke it after every local compiler error or
small fix. During development, use the affected-case loop in
`skills/testing/SKILL.md` with the current coder and the existing project runner.
Reuse already-current complete evidence rather than running a second scan.
Choosing fewer cases for local feedback never changes the final input contract.

When the human requests delivery of a correct compiler with optimization handled
separately, finish with current full execution/comparison evidence and a handoff
identifying the compiler revision, build/run commands, case manifest, comparison
policies and reports. Do not invoke optimization or schedule a performance round
on completion. Later human-directed work uses `skills/optimization/SKILL.md`.
This instruction does not change an engine acceptance scope or claim an unmet
performance gate passed; retain the existing engine contract when using its CLI.

Honor the target input's `Acceptance scope` and persisted `acceptance_scope`.
For `correctness_only`, current G8 and required dynamic resource evidence complete
the delivery through final validation. Do not request performance metrics or
enter optimization, and do not assert G9 passed. Preserve all required worker
configurations, applicable specialized instructions and comparison policies.

Use the project runner to enumerate every declared case and its comparison
policy into an `input-regression/v1` manifest. Read the schema at
`schemas/input-regression.schema.json` from the workflow.

1. Build the compiler and runner once for this version before preparing the
   regression, or reuse a demonstrably current build through the project scripts.
2. Save the manifest under `docs/compiler-agent/` and invoke
   `regression-prepare --manifest <path>` before execution. Keep the returned
   run id and engine-written invocation path.
3. Execute every case with the generated compiler, comparing to the original
   reference under the unchanged policy. No filtering or skipped cases count
   as success. Record per-case `compiled`, `executed`, `compared` and `passed`.
   Compilation/build errors, generated-program runtime errors and comparison
   failures on valid required inputs are compiler correctness failures in the
   same repair path. Record the failed stage and diagnostics, and continue with
   the rest of the manifest. A compilation/build failure with no runnable artifact has
   all four flags false; preserve any stages genuinely completed for later
   failures. Do not abort the report on the first compiler error or claim the
   unexecuted stages passed. These failures enter the same grouped coding repair
   and default attack path; successful target execution is not a prerequisite.
   For an A100 project or an input declaring `Required execution evidence: resources`, marked
   representative cases must additionally report `artifact_sha256` and a
   `resource_evidence` binding (`path`, `sha256`). Its raw runner observations
   include this prepared `run_id`, `case_id`, artifact identity, executed variant,
   positive `instruction_counts` for the required instruction witnesses and
   actual overlapping useful work on distinct eligible units. The engine checks
   these in the same regression record, including on later status reads.
4. Write the report with the run id and actual command under
   `docs/compiler-agent/`, then call `regression-record --file <path>`.
5. Failure results lead to scoped coding repairs under the same rules regardless
   of the failed stage; independent debug remains the last resort. Missing or stale
   evidence requires verification before acceptance, not repeated full scans during
   each local edit. Do not rewrite functioning code to supplement a record.

A census may cite this report as `regression_report`; both entry points use the
same correctness verdict. Legacy `validate --result` booleans are observations,
not proof. Existing complete, unchanged prepared results can be reused.

For A100 native operators, apply `A100-NATIVE-OPERATOR` and
conditionally `A100-OPERATOR-TIMING` in the [target knowledge](../../docs/compiler-knowledge/targets/k3-a100.md):
execute the delivered binary without Python in its runtime environment, including
any subprocesses or dynamically loaded dependencies. Compare complete outputs
at 1/2/4/8 compute threads against the unchanged reference policy; the external
reference/comparison harness may use Python. Only when performance is in scope,
report startup-inclusive process time
and complete steady-state operator time separately, warming up and repeating in
one process with pool/workspace reuse. Keep all dispatch, stages, necessary
synchronization, merge and per-call preparation inside the steady-state boundary.
Retain the existing multi-core/IME evidence; record these native-execution checks
in ordinary project reports without adding an engine gate or evidence schema.

Final validation is not a second compulsory execution when current full input
evidence already exists. Extra audits, maturity levels and unsupported optional
modes do not expand the original input contract.

When guidance requests `prepare_verification`, the manager submits or amends a
concrete validation task through task-submit/task-amend. Use capability
`validation` and tag `input-regression`. Put `verification_subjects` in the
inputs and retain real implementation prerequisites as dependencies. A delivery
awaiting evidence must not be a completion dependency of the task verifying it.
The engine does not create this task or charge it to the repair budget. The
manager schedules full verification at the appropriate batch or acceptance
boundary, retaining any existing hard prerequisites. Reuse current full evidence;
otherwise prepare and execute the complete input set. Do not submit a partial
report to satisfy the existing full-regression entry point.
