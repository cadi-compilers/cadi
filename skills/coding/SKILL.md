---
name: coding
description: Use when you are a coding worker on one delegated task or repair group. Execute exactly one task from the implementation DAG. Read the task contract and its interfaces, write a local plan, implement only that task, build it, run its tests and report evidence. Raise a design issue instead of redesigning the architecture.
---

# Coding

## Work contract
Read the engine-built TaskInput, sourced target facts, affected interfaces and
existing implementation. Work only on this task. Each attempt is a fresh worker;
within that attempt keep your accumulated context through reproduction, diagnosis,
implementation and repeated local verification. Persist facts and results in the
project so a genuine interruption or later handoff does not lose the work.
Read relevant knowledge and report sections through existing tools; do not reread
whole role contracts or unrelated history that the current input already supplies.

Honor `acceptance_scope` in the TaskInput. Under `correctness_only`, implement
and compare complete native execution with the required worker configurations
and specialized instruction paths. Timing output and measured optimization are
outside this scope. The basic passes in `IR-BASIC-OPTIMIZATIONS` remain ordinary
implementation work: wire them into the normal pipeline, exercise actual legal
rewrites and rejection cases, and compare results with the passes enabled.
Use coding/input task metadata for them, not the measured-performance markers.

For A100 backend/runtime work, follow the injected `A100-NATIVE-OPERATOR` and
`A100-OPERATOR-TIMING` entries; read their Detail in the workflow's
[target knowledge](../../docs/compiler-knowledge/targets/k3-a100.md) when designing
range loops, stage synchronization or workspace lifetime. Generate the operator's
execution logic in assembly and link common native services; keep Python out of
the delivered program. Implement the reviewed 1/2/4/8-thread, RVV and applicable
IME paths without moving per-program dispatch back into the Python harness.

1. Identify the input semantics and the real producer/consumer boundary involved.
2. Reproduce the defect or establish an end-to-end slice before changing code.
3. Implement the common mechanism that handles the affected inputs. Preserve
   type widths, signedness, masks, indexing, memory behavior and numerical policy.
4. Exercise real neighboring outputs. A unit test, generation or build alone is
   not an executed-and-compared result. Use independent references; never alter
   the reference or tolerance to obtain a pass.
5. Run affected cases and neighboring uses of the same rule. Broaden coverage for
   shared pass, ABI or runtime changes. Repeat diagnosis, modification and local
   execution/comparison while defects remain within the task and explicit budget.
   Reuse the project's runner and tools; do not build a workflow test platform.
   Full input scans belong at repair-batch closure or final acceptance, or when
   explicitly assigned. Prepare a full manifest before such execution and record
   its per-case report afterward; local passing rows never establish G8.
6. File the structured TaskReport when the task is complete or the attempt truly
   must end, with invocation identity, changed paths, commands, observations and
   any remaining failures. A failing command is evidence to continue working,
   not an instruction to submit terminal FAILED. The engine handles commits and
   task state; do not claim completion merely to retain a passing-looking report.
7. Keep history clean. Compiler tests are deliverables: put them under `tests/`.
   One-off repro scripts, probes and temporary cases go in `.workflow/scratch/`
   or `/tmp`, never the project root. Write build outputs, logs and run outputs
   under `build/`, `.workflow/` or an ignored directory. The engine commit stages
   only what belongs in history; whatever it leaves out is listed in
   `docs/compiler-agent/UNCOMMITTED.json`.

## One compiler-defect repair loop
For valid required inputs, compilation/build errors, generated-program runtime
errors and incorrect results are compiler correctness defects. Preserve the
actual stage, command, exit status and diagnostic, then continue the same repair
loop. A compile fix that reveals a runtime or comparison error does not require
a new worker, task, attack group or logical budget slot within the same scope.
Missing tools, reference-service faults and session cancellation are separate
from reproducible compiler defects; do not infer a cause from a raw exit code.

## Terminal report routing
These classifications apply when this attempt actually ends, not to every local
failure. Keep failing commands and hypotheses in the evidence while working.

- Unresolved reproducible compiler defect: `FAILED`, failure_kind `implementation`.
- Missing current execution proof: failure_kind `verification`.
- Missing report metadata or output declaration: failure_kind `bookkeeping`.
- A declared contract that must change: `DESIGN_ISSUE`, with `contract_change`,
  affected contracts, files, cases and a concrete reproduction. Do not redesign
  the entire compiler.
- A code defect outside your task with the contract intact: fix it if small
  (`adjacent_fixes`), else `remaining_work` — never a design issue. See
  [design issue or repair](references/design-issue-or-repair.md); read it before
  filing any `DESIGN_ISSUE`.
- Genuine unavailable external requirement: `EXTERNAL_BLOCKER` with attempted
  recovery. Hard or slow work is not an external blocker.

## Independent debug is the last resort
Investigate and repair in the current attempt first; change hypotheses using
observed evidence rather than repeating the same guess. Difficulty, long elapsed
time, missing metadata or a number of failed commands do not trigger debug.
Only when evidence shows a concrete need for independent diagnosis, give the
manager the reproduction, already-tested explanations, saved work and unresolved
question. There is no fixed failure count or required number of hypotheses.
Proven contract defects (a declared contract must change) can raise DesignIssue
directly without a debug detour.

A formal debug handoff follows the end of this coding execution; a later coder
uses the saved report and artifacts, not a resumed version of this conversation.
A command timeout is a result to diagnose, not automatically the end of an
attempt. If the session ends or an explicit attempt limit is exhausted, preserve
partial work and actual failures honestly for recovery through existing tools.

## Class-based repair
Use the scan's failing cases and first incorrect stage to fix a shared cause.
A class count falling to zero does not prove its cases passed: execute them
through comparison. Preserve fixes in other case groups; use local checks during
the batch and rerun the full input set when the repair round has converged. A new
failure may expose the next broken stage and remains compiler repair work.
Respect the task bundle's case bindings. Correctness repair allows two rounds,
ten logical tasks each. Preserve partial work on interruption; the manager can
restart a fresh worker on the same task ID without consuming another task slot.

For a formally bound repair group, use the sealed attack cases and existing
broker checks. Do not generate a new attack for every local failure or reset a
group when the failing stage changes. Initial implementation does not create an
attack group for each unsuccessful command. An accepted terminal report closes
its invocation; later failed checks may require a new attempt, not a claim that
the old coder session continued.

Do not implement hidden-set or maturity work merely because it appears in old
notes. No operator name dispatch, special-case answers or reference fallback.
A fastpath must be legal for its structural guard and have a correct fallback.
No minimum lines, fixed steps, component depth rungs or mandatory phase-wide
extras are part of task completion. An input-required capability remains work.

Do not hand-edit `ARCHITECTURE_CONSTRAINTS.json` to fit implementation. Raise a DesignIssue and obtain fresh review for semantic changes.

Report actual execution evidence and preserve the delivery history.

## Depth levels
A task tagged `depth:<component>:L<n>` lands that level: implement the
capability for real, and make its declared property pass while its witness
fails (`architecture-check --run`). A property that also passes with the
mechanism disabled is vacuous and does not count. Never special-case an
operator or kernel name below the frontend.

## References
- Per-stage depth, interface discipline and class-based repair in detail: [coding-discipline.md](references/coding-discipline.md).
