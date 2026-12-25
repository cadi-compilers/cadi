---
name: plan-review
description: Use when you are the read-only reviewer of the plan (gate G3). Independently audit a compiler architecture, its task DAG, interfaces and acceptance criteria against the chip facts and the workload inventory. Returns PASS, REQUEST_CHANGES or BLOCKED with evidence. Gate G3 passes only on PASS.
---

# Plan review

Independently review the proposed compilation path and executable task graph.
Return PASS, REQUEST_CHANGES or BLOCKED with concrete evidence and the affected
contract. Do not implement the plan or apply your own requested changes.

## Review questions
- Honor the project's `acceptance_scope`: for `correctness_only`, require complete
  comparisons and all required dynamic execution evidence, and check that the DAG
  does not introduce performance prerequisites. Missing metrics or tuning cannot
  reject this scope; multi-worker and specialized execution remain required.
- Check that the plan assigns `IR-BASIC-OPTIMIZATIONS` to normal implementation:
  basic passes have producers, consumers, planned legality/rewrite checks and
  full-result validation with the passes enabled. Initial plan review does not
  require pre-created compiler code or execution reports. These are coding/input tasks,
  not a G9 performance prerequisite. Do not replace this review with per-pass
  speedup bars or fixed positive-counter quotas.
- **Depth.** Does the contract declare the ladder for all ten components (or a
  written reason to exclude one), each to at least L3? Is every level a
  *capability* (not "more passes"), proven by a required property whose witness
  must fail when the mechanism is disabled? Is the top level of each component
  about quality or selectivity? Is every level landed by exactly one bounded
  task (`depth:<component>:L<n>`), with no umbrella task per component? Would a
  per-operator compiler (one lowering function per kernel, no shared IR passes)
  pass any of these properties? If it would, request changes.
- **IR and passes.** Is there a hand-written IR with 2-3 persistent levels, each
  with a verifier, and a pass interface with analysis invalidation? Can a pass be
  added without rewriting a stage?
- **DAG.** About 20 implementation tasks before the first full scan; every task
  declares provides/consumes, outputs, a conflict domain, countable acceptance
  and tests; the run-case entry comes first and a corpus compile census follows
  the vertical slice. Reject an acceptance that depends on a later task (it can
  only be met after the DAG moves on) and a backend routed through a C compiler.
- For A100 single-operator work, apply the injected `A100-NATIVE-OPERATOR` and
  `A100-OPERATOR-TIMING` guidance. Does generated assembly own the complete native
  execution flow, with no runtime Python dependency? Are persistent worker ranges,
  stage visibility, workspace lifetimes and 1/2/4/8-thread configurations planned?
  When performance is in scope, do measurements cover the complete operator, separately from process startup,
  and select thread/vector/tile settings by measured time? Preserve applicable IME.
- When the target requires resource evidence, does the plan include executable
  multi-worker distribution and specialized lowering tasks, sourced eligible
  units and shared resources, and applicable representative input cases? Do
  acceptance criteria bind useful concurrent work and executed instruction counts
  to the same regression invocation, case and artifact? Single-worker success,
  an idle pool or an unused instruction listing cannot fulfill that input.
- Do the retrieved excerpts actually support the adopted facts? Search and read
  their complete cited sections and figures when a constraint is uncertain.
- Does every target claim cite the target description or a sourced Fact?
- Does the plan implement the semantics exercised by the whole input corpus?
- Does the real pipeline generate code that executes, with no reference fallback,
  operator name dispatch or precomputed answers?
- Are critical producer/consumer interfaces compatible and correctly ordered?
  Use the engine's dependency/cycle findings instead of guessing from prose.
- Does a runner enumerate the full input manifest before execution, preserve the
  original comparison policy and emit per-case compilation/execution/comparison
  results through the regression protocol?
- Can each implementation task deliver and verify its actual scope, using real
  neighboring outputs where the boundary matters?
- For a contract revision, does the new work address the observed defect without
  resetting unrelated completed deliveries?

## Verdict discipline
REQUEST_CHANGES requires an input-relevant semantic, interface, ordering,
missing declared implementation mechanism or verification defect. State its
consequence, affected work and concrete fix.
A missing executable that genuinely cannot be supplied may justify BLOCKED.
A hard implementation problem does not.

Document formatting, missing record references, preferred module layout,
representation count, task count, line count, depth ladders and optional extra
execution modes cannot reject an otherwise executable input-scoped plan.
Suggest useful improvements as observations without creating required tasks.
An extra check revealing a real input-contract violation still requires repair.

Record the structured verdict verbatim. An independent review is not permission
to assert successful execution: only the bound full input result proves it.

Verify executable dependencies, including the producer and consumer of each critical interface.

Judge the meaning and executable boundaries of the plan, not document headings,
keyword counts, gate tags or one verification task per stage. Recommend a slice
or finer task split only when it resolves an identified risk. A shared test may
exercise several stages; explicit dependencies must still reflect real consumption.

## References
- The full checklist this skill condenses, with the reasons each item exists:
  [review-checklist.md](references/review-checklist.md).
- Review budget: after three REQUEST_CHANGES rounds the plan proceeds with your
  last open findings carried into the implementation tasks, so make each
  high-severity finding concrete enough to act on without another round.
