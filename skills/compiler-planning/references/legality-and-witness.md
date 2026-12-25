# Legality and witnesses

## Legality checklist (answer each for your rewrite)
- **Effects**: does it move, merge or delete a load/store/atomic? Then prove no intervening
  write to the same location (alias analysis) and no change of order between visible effects.
- **Masks**: masked-off lanes perform no access and keep the declared value; a rewrite must
  not turn a masked access into an unmasked one or change `other`.
- **Integer semantics**: width, signedness, overflow wrap; strength reduction of division
  must handle negative values as the language defines (truncation vs floor).
- **Floating point**: reassociation, FMA contraction and approximations are allowed only
  within the case tolerance; NaN/inf/-0.0 behaviour of the source must be kept unless the
  tolerance covers it.
- **Control flow**: hoisting out of a loop needs the value to be loop-invariant **and** the
  computation safe to execute when the loop runs zero times (or guard it).
- **Specialization**: a value is constant only if it is the same for every case sharing the
  compile identity.
- **Resources**: hoisting/rematerialization changes register pressure; check spills.

## Witness tests
- **fires**: a minimal kernel where the pass must apply; assert the IR after the pass (or the
  `fired` counter) and the executed result against the reference.
- **declines**: the closest unsafe variant (aliasing store between two loads, loop with zero
  trip count, masked lane, signed division by a negative power of two); assert the decline
  reason counter and the correct result.
- **off-switch**: the same kernels with the pass disabled produce the same correct results.
- A witness must fail before the pass exists (or with it disabled, for fires). A test that
  passes either way does not test the pass.

## Counters
`fired`, `declined{reason}` per pass, printed by `--pass-stats`. On the corpus, a pass with
0 fires is at the wrong level or has a too-strict precondition; a pass with many declines of
one reason shows what analysis to improve next.
