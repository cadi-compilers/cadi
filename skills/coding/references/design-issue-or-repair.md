# Design issue or repair?

A `DESIGN_ISSUE` stops implementation for the whole run: running workers
drain, the plan is revised and the architecture review starts over. Use it
only for what it exists for — a **declared contract that is wrong**. Most
defects found while coding are not that.

## The test

> Does the fix require changing declared contract text — an interface, an IR
> property, a stage's responsibility, a task's acceptance line, or a
> `behaviour` property in `ARCHITECTURE_CONSTRAINTS.json`?

- **No** → it is not a design issue, whatever file it is in.
- **Yes** → `DESIGN_ISSUE`, and name the change in `contract_change`.

A design issue report without `contract_change` is routed by the engine as
repair work (`remaining_work`) and does not replan.

## Route by case

| What you found | Route |
|---|---|
| A bug in delivered code, the contract is right (wrong loop bound, wrong argument, stale constant, wrong bind order) — **small** | Fix it in this attempt, even outside your allowed paths. Add a regression test. List it in `adjacent_fixes` (`file: what and which test`). |
| The same, but **large**, or in a file another running task is changing | Finish what you can; report `COMPLETED` or `FAILED` with a `remaining_work` item `repair: <root cause> | fix: <change> | files: <…>`. The manager submits the repair. |
| Capability the architecture already plans but nobody implemented yet (an instruction row, a conversion form, a lowering case) | Implementation work: do it if it is in your scope, else `remaining_work`. |
| Your task's premise was wrong (the cause is elsewhere than the contract said) | Report what is actually wrong as above; the task's goal text is not a contract to redesign. |
| Missing documentation, path declarations or coverage rows | Record supplementation (`remap-path`, report fields), never a design issue. |
| Two declared contracts contradict each other, a stage cannot express what an earlier stage must hand it, or an acceptance line is impossible as written | `DESIGN_ISSUE` with `contract_change`. |

"Small" means: no interface or contract change, a focused diff (tens of
lines, not a rewrite), and a regression test that fails before and passes after.
When unsure between small and large, prefer `remaining_work`: it costs one
follow-up task, while a needless design issue costs a replan, a fresh review
and a stalled run.

## Examples from a real run

Seven design issues in one run were all code defects with unchanged contracts
and cost about five hours of stalled implementation plus fourteen review
verdicts: a verifier loop that also type-checked the mask operand, a one-line
wrong argument in the tracer, a driver argument bind order under register
overflow, a stale frame-size constant, a mask pinned to `v0` for its whole live
range, and two cases of planned instructions or conversions not yet
implemented. Each was an `adjacent_fixes` or `remaining_work` item.
