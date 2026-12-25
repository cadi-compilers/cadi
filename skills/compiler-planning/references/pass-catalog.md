# Pass catalog (from earlier projects; preconditions matter more than numbers)

## Worth porting

| Transform | Preconditions | Needs | Where |
|---|---|---|---|
| branch scaffolding removal + compare/branch fusion | empty move edges via trampoline; compare result has a single reader | module-level def-use incl. branch edge arguments | emitter, before the generic peephole |
| edge reload deferral | reload reads only the spill slot; per-block fresh values | end-of-block scan, terminator argument table | emitter |
| block-level materialization cache + exact vector-config dedup | merge only when configuration AND length are identical | active-region tracking at emission | emission choke point |
| compile-time contiguity predicate -> unit-stride masked load | offset tree proves unit column coefficient, chunk % VL == 0, base step == VL; decline -> located fallback | offset tree from frontend/lowering | lowering of loads/stores |
| dead/superseded setter removal family | physical-register death proven on the final stream (with known hole classes closed) | final-stream scan helper shared by all rules | emitter peephole |
| machine-IR loop rotation | single back edge, unique preheader, header only computes the condition, zero-trip safety guarded | natural loops + dominance | after lowering, before legalization; profitability must include measured net with allocator effect |
| block-scoped split reload | one reload observed-equivalent within a def-free block | def-use chains | inside the allocator |
| vector polynomial math family (exp, log, erf, floor, sin, cos) | dispatch by (function, element width); full-range guard + library fallback switch; tolerance-checked against a strict host simulation | none | lowering |
| widened staging lane index | sign-extended index values survive in 64-bit registers; doubled element width exact | none | lowering staging |
| strided-load packing for matrix operands | uniform byte stride, guarded count, zero-filled contiguous staging, element-size alignment | execution evidence for the strided form | lowering pack decision |

## Do not retry unchanged

| Negative result | Why | Retry only when |
|---|---|---|
| unbounded machine-level LICM of constants | one kernel -2.5%, another +8.1%: ~100 hoisted constants per preheader blew up remat | pressure-aware design (live-range accounting, multi-use constants only) |
| capped constant hoisting | net negative twice; worse on a more evolved tree | same as above, re-measured on the current tree |
| rewriting set-length destinations to the zero register | crash classes; zero gain by construction | the spill/restore interaction is explained by a trace |
| doubling vector grouping everywhere | ~0 effect, pressure risk | cycle-level evidence, or per-case pressure-based choice |
| splitting chunk masks | +0.3..1.5% on small cases with one chunk per program | multi-chunk-per-program shapes exist |
| cross-block vector-config propagation in the emitter | failed; region invariant blocks it | region invariants redesigned |
