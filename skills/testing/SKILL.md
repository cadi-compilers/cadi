---
name: testing
description: Use when writing or running compiler tests in a coding or validation task. Define and run the layered test pyramid for a compiler project - unit, IR verification, lowering, codegen, runtime and end-to-end - where the end-to-end method is derived from the chip's toolchain and runtime facts rather than hardcoded.
---

# Testing

Test the actual generated program against an independently computed reference.
Preserve the input workload's shapes, types and comparison policy. Do not count
successful generation or build as successful execution.

Compiler tests are deliverables kept under `tests/`. A one-off reproduction belongs
in `.workflow/scratch/` or `/tmp`; promote it into `tests/` as a real test only
when it guards a rule worth keeping. Run outputs and logs never enter history.

Use a timeout for every long-running command; an unbounded wait is not progress.
Keep the suite cheap enough to run every attempt: a fast default tier, long
batteries behind a full-tier flag, a per-file time budget, streamed batteries and
a shared seed cache ([test suite cost](references/testing-depth.md#test-suite-cost)). For a complex failure, localize the first incorrect stage
with independent intermediate expectations; do not weaken end-to-end acceptance.
Keep producer/consumer boundary tests when they expose a real integration risk.

Use the existing project runner and tools. During development or a repair batch,
test the original failures, affected operators and neighboring shared features;
expand the scope for common pass, ABI and runtime changes. Keep this feedback
inside the current coding attempt while it can make progress. An individual
failing check does not require a terminal FAILED report or independent debugger.
At batch closure or final acceptance, run full validation if current complete
evidence is missing or stale. A stale G8 does not itself require an immediate
full scan after each edit, and a local pass never grants G8. Project scripts may
reuse valid builds or references and checkpoint a frozen run; do not combine
passing rows from different program versions or introduce a new workflow runner.

For the full input scan use `skills/final-validation/SKILL.md`: enumerate the
manifest, prepare the invocation, execute every input case, and record the per-case
report. Missing, duplicate, skipped or changed cases cannot pass full coverage.
Classification derives from that execution evidence and feeds scoped repair.
Compilation/build errors, generated-program runtime errors and result mismatches
on valid required inputs are all compiler correctness failures in the same repair
path. Retain their distinct stages and diagnostics and continue a full scan.
Within a local repair, continue diagnosis and correction in the current coder;
do not restart the task or its attack group just because the failed stage changed.
A case that did not compile has `compiled=false`, `executed=false`,
`compared=false`, `passed=false`;
never invent later-stage success. Bound coding repairs for these failures receive
the same default attack checks, without waiting for an executable.

A current full result can be reused. Changed program or input evidence needs a
new run before final acceptance; document corrections do not. Missing executables
caused by candidate compilation errors remain compiler failures; missing external
tools, reference-service faults and interrupted workers require their own actual
diagnosis, not fabricated compiler failures or passing rows.
Extra maturity, hidden-set or optional runtime checks are separate observations
and cannot expand completion scope.

Test-authoring needs a writable worker; independent review remains read-only.

Do not hand-edit `ARCHITECTURE_CONSTRAINTS.json` to fit implementation. Raise a DesignIssue and obtain fresh review for semantic changes.

## References
- The layered test pyramid and the depth level each stage must deliver: [testing-depth.md](references/testing-depth.md).
