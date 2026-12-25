# IR and pass infrastructure

Goal: one fixed backend, but **adding an analysis or optimization pass at any level is a
small, local change**. A project that skips this ends with transformations hard-wired into
a lowering monolith, where every later optimization is surgery (observed: a 13k-line
vectorizer read 351 times by ten tasks; TIR-level passes that never fired because the cost
was created later in lowering).

## Contents
1. Levels and their verifiers
2. The pass interface
3. Analysis manager and invalidation
4. Pipelines, switches and artifact identity
5. Observability
6. Structural predicates
7. Register-allocator interface
8. Where lowering logic lives

## 1. Levels and their verifiers

Each IR level has: a data structure, a printer (and ideally a parser) for dumps, and a
**verifier** that rejects malformed modules (use before def, missing join for a loop-carried
value, type/width mismatch, illegal operand grouping...). Run the verifier after every pass
in debug mode and at every level boundary always. A verifier that never rejects anything
is not a verifier: each has a test feeding a hand-broken module.

Typical levels for a tile language on one target:

| Level | Represents | Owns facts about |
|---|---|---|
| tile IR (target independent) | tensors/tiles, masks, block pointers, structured control flow | shapes, broadcasting, dtypes, reductions/scans, memory effects |
| machine IR, virtual registers | target instructions, vector configuration regions, loops/branches | instruction choice, vector/matrix legality, address arithmetic |
| machine IR, physical registers | after allocation and frame layout | spills, register pressure, physical data flow |
| assembly/object | text emitted for the external assembler | nothing new: emission is mechanical |

## 2. The pass interface

```python
class Pass:
    name: str                      # unique, used in pipelines, switches and dumps
    level: str                     # "tile" | "mir" | "mir-post-ra" | ...
    requires: tuple[str, ...] = () # analyses this pass reads
    preserves: tuple[str, ...] = ()# analyses still valid after it runs ("all" allowed)
    def run(self, module, ctx) -> bool:   # True if the module changed
        ...
```

`ctx` gives access to analyses (`ctx.get("dominance", fn)`), statistics
(`ctx.stat("fired")`, `ctx.decline("reason")`), target info, and options. A pass never
reaches into another pass's state.

## 3. Analysis manager and invalidation

```python
class AnalysisManager:
    def get(self, name, unit):          # compute on demand, cache per (name, unit)
    def invalidate(self, unit, preserved):  # drop every cached analysis not in preserved
```

After `run` returns True, the pass manager invalidates everything not in `preserves`.
A stale analysis is never read. Test: mutate a module, assert the dependent analysis is
recomputed; force a stale answer and the dependent pass's test must fail.

Typical analyses: CFG/dominance, loop structure, def-use, liveness, alias/effects, value
ranges/known bits, shape/stride facts (contiguity, alignment, unit stride), register
pressure.

## 4. Pipelines, switches and artifact identity

- A pipeline is data: `tile(canonicalize,cse,dce,licm),lower-tiles,lower-vector,mir(addr-rec,cse),ra,post-ra(dedup-vsetvli),emit`.
- Every pass has a switch (`--disable-pass=licm` / env var) and the effective pipeline is part
  of the compile cache key, so an artifact built with other passes is never reused.
- Fixed-point iteration (re-running a pass group until nothing changes) happens only within one
  level's segment, with an iteration cap; non-convergence is a reported diagnostic, never a
  silent loop. Instruction selection and register allocation are barriers that are never
  iterated back across. Mandatory lowering stages are not optional and keep their order.
- Running with all optional passes disabled must still produce correct code. This is the
  correctness baseline every pass is compared against.

## 5. Observability

- `--print-after=<pass>` / `--print-after-all` dumps the module after a pass.
- Per pass: `fired` and `declined{reason}` counters, printed with `--pass-stats`.
- Source positions survive lowering so a dump line can be traced to the kernel line.
- With these, the first wrong stage is found by bisection (disable passes / compare dumps),
  not guessed from the final symptom.

## 6. Structural predicates

Many legal fast paths depend on facts like "this access is contiguous", "this base is
aligned to 64", "this loop trip count is a multiple of VL". Make each a named predicate
with: the analysis it uses, a decline counter with reasons, and a located fallback to the
general path. Predicates are proven at compile time where possible; a runtime guard is a
planned choice with its own test.

## 7. Register-allocator interface

The allocator is a pass at its own level, but it also exports queries other passes use to
decide profitability: live ranges, pressure per program point/region, spill counts. A
pre-allocation pass that hoists or rematerializes must consult pressure; otherwise it can
improve one kernel and spill another.

## 8. Where lowering logic lives

Lowering from tile IR to machine IR is a sequence of passes, each with a contract (what it
accepts, what it guarantees, what it refuses): e.g. partition/tiling -> vectorize
elementwise -> reductions/scans -> matrix (dot) lowering -> address/predicate materialization
-> legalization. Each pass lives in its own module with its own tests. Shared helpers
(address builders, mask builders, per-block constant caches) are modules too, owned by one
task and extended by later ones.
