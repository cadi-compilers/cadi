# Which level owns which cost

From a previous project on a vector + matrix RISC-V target: 85-95% of dynamic instructions per
call were compiler-made scaffolding, not the operator's arithmetic. Tile-level passes fired
0 times on that scaffolding because it is created later, in lowering. The fixes that worked
were made at the level that created each cost.

| Cost / defect class | Created by | Fix at | Wrong level (observed) |
|---|---|---|---|
| per-element math library calls for transcendental functions | emission of vector math ops | lowering: vector polynomial forms with range guards and a fallback switch | tile IR (constant folding already done), emitter (cannot change call structure) |
| constants rematerialized inside blocks | lowering loop bodies + allocator remat | lowering: per-block constant cache; emitter: zero-register forms | machine-level hoisting (twice net negative from register pressure); tile level fired 0 |
| vector configuration churn (repeated set-length instructions) | lowering mixed widths, regions not crossing blocks | emitter: exact dedup of identical configurations; lowering: fewer width changes | cross-block propagation in the emitter (failed) |
| reload / remat traffic | register allocator | allocator: block-scoped split reload; emitter: defer edge reloads | - |
| branch scaffolding (per-edge moves, counted loop headers) | emitter, loop form | emitter: branch fusion and stub removal (needs def-use, not text scans); machine IR: loop rotation (only with pressure-aware profitability) | - |
| guarded narrow memory machines (runtime contiguity proofs) | lowering | lowering: compile-time structural predicates choosing unit-stride masked loads | - |
| address multiply trees rebuilt per access | lowering | lowering: address recurrences, packed strided loads, address CSE | - |
| per-iteration predicate pairs in counted loops | loop lowering | machine IR loop rotation (gated by allocator stability) | - |
| dispatch skeleton per call | native runtime | runtime | not a codegen problem |

Rules derived from it:
- Ask first: at which level is this cost created, and which facts does that level own?
- A transformation that changes CFG or live-range shape must carry a measured net effect
  including allocator perturbation; the allocator recolors globally and can erase the gain.
- Block-local sharing (caches at the emission choke point) beats global hoisting when
  register pressure is high.
- Proving a physical register dead needs the final instruction stream; proving a value dead
  needs machine-IR def-use. Use the right one (each has failed when used for the other).
