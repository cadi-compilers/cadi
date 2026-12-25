

# Compiler development

Two inputs define the project: a target description and an operator corpus.
Target knowledge enters as sourced facts. The main loop is preparation → input
correctness → scope-selected completion; measured optimization runs only when
in scope. Basic compiler optimizations remain ordinary implementation work.

Preparation discovers usable execution capabilities, maps corpus semantics,
plans the real compilation path and obtains independent review. No uniform IR
count, parallel mode, task count, maturity ladder or line threshold is imposed.

Correctness builds an end-to-end path, executes all inputs, classifies failures
and repairs their shared causes. `regression-prepare` fixes the case manifest,
comparison policies and program identity before execution. `regression-record`
binds the per-case report. This result, not task bookkeeping or a census count,
is the sole current correctness verdict.

The current coder keeps its attempt through reproduction, diagnosis, changes
and repeated local execution/comparison. For valid required inputs, compilation,
build, generated-program runtime and comparison failures are compiler correctness
defects in one repair loop. A failed command does not require a terminal FAILED
report or a replacement worker. Preserve the actual stage and evidence.

Use original failures, affected cases and related shared features while working.
Consolidate full scans at batch convergence or final acceptance; a stale G8 is
not itself a request to scan after every edit. Local passing cases never grant
G8. Reuse existing tools and project runner scripts, not another test platform.

Per-case compilation/build failures are recorded even without an executable;
the runner continues the full manifest with truthful stage flags and diagnostics.
Bound coding repairs receive the same default attack prerequisite for compile,
runtime and comparison failures. The attacker reads the bound report; candidate
compilation failures during private checks count as failed cases too.
Attack is a prerequisite for a formally bound coding repair group, not every
unsuccessful local command. Reuse the sealed group across stage changes and
recovery; initial development does not create attacks for each failed test.

A current full pass permits scope-selected completion or optimization even when process records remain.
Unknown or stale evidence requests verification. Real input failures request
repair. Record gaps and advisory capabilities cannot requeue working code.

Optimization measures a baseline, chooses a bottleneck-driven candidate, then
measures and reruns correctness. Only reproduced improvement with a full input
pass completes optimization. No extra audit objective is a second leave gate.

Ordinary debugging stays with the current coder. Independent debug is a last
resort chosen by the manager when evidence explains why another diagnosis is
needed, not after a fixed failure count. Preserve reproduction, tried hypotheses
and current work before ending the old execution. After a formal handoff, a new
coder uses the saved diagnosis; do not promise to resume the ended session.
A proven contract defect can go directly through DesignIssue and fresh review;
completed deliveries remain
history and affected repair work is explicit. Active writers must settle before
accepting a phase result. Interrupted invocations are recovered without duplicate
writers or fabricated reports.

Legacy phase names and early gate milestones remain readable. All adapters use
the same engine policy. State, prepared invocations, report bindings and recovery
information persist under `docs/compiler-agent/`; the conversation is not state.
