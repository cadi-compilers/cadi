# Target: SpacemiT K3 A100 — QEMU functional development

This document describes the target for a compiler that lowers the Triton
operators in `ops/` to complete, standalone native RISC-V programs that run on
the A100 cores of the SpacemiT K3. Development runs use the pinned functional
emulator; running on the board is a later porting step.

Provenance labels:
- **FACT** — observed on this host; the record or probe that showed it is cited.
- **DOCUMENTED** — a hardware property from a cited vendor document, not measured here.
- **POLICY** — this project's required compiler behaviour.
- **UNKNOWN** — not verified; must not be treated as a capability.

Knowledge profile: k3-a100
Acceptance scope: correctness_only
Required execution evidence: resources

## Project scope

**POLICY** Generated computation targets A100 cores only. Support 1, 2, 4 and 8
compute workers, RVV vectorization, and real IME matrix paths wherever a case's
arithmetic maps onto them. The two inputs are this description and `ops/`.

**POLICY** Acceptance is correctness only: every case is compiled, executed under
QEMU and compared with its original comparison policy. No performance target,
benchmark or measured performance round is required.

**POLICY** This is a real compiler, not a per-operator code generator. Basic
optimizations (CSE, DCE, constant folding and propagation, copy propagation,
strength reduction, LICM) are implementation requirements, applied under their
legality conditions and validated on the original cases. The compiler's depth is
declared and checked as a ladder of capabilities (section 8): every required
level is reached before the run can close. None of this needs timing or speedup
evidence. Sections 8 and 9 are the compiler requirements and the completion
definition every planner, reviewer and coder works to.

## 1. Target identity

**DOCUMENTED** K3 integrates eight A100 AI cores next to X100 general-purpose
cores; only A100 cores are targeted (`target/sources/k3-cpu.md`, §8).

**DOCUMENTED** A100 implements the RVA23 profile (without the hypervisor
extension) with RVV 1.0 at VLEN = 1024 bits (`target/sources/k3-cpu.md`, §8.2).

**DOCUMENTED** The IME matrix extension v0.6 provides dense matrix
multiply-accumulate: int8×int8 and int4×int4 with int32 accumulation, and
FP16/BF16 with FP32 accumulation (`target/sources/ime-v0.6.md`, §1.6, §1.7, §5).
Tile shapes, operand layout, LMUL, register grouping, overlap restrictions and
implicit control state come from that specification, never from these summary
lines. Current IME requires LMUL=1 and disallows destination/source overlap;
grouped destinations and sliding-window operands carry further alignment rules.

@QEMU_PROBES_FACT@

## 2. Compiler target boundary (the codegen contract)

```text
Triton operator (ops/suite/**) + this target description
  -> this compiler: frontend, semantic IR, analyses and passes, work partition,
     vector/matrix lowering, instruction selection, register allocation,
     stages and program-level assembly
  -> the declared assembler and linker + a common native runtime library
  -> one standalone native executable per operator (and per compile identity)
  -> QEMU now; the A100 board after porting
```

**POLICY** The compiler generates the complete single-operator program: entry and
argument binding, worker range loops, the computation, constants and workspace
descriptions. A precompiled common C/C++ runtime may provide threads,
synchronization, memory and I/O; it contains no operator-specific code. Do not
generate a C/C++ translation unit per operator and hand code generation to GCC or
LLVM: instruction selection and register allocation belong to this compiler.

**POLICY** Python may compile, prepare inputs and compare outputs outside the
executable. Once launched, the operator program must not start, embed or call
Python: program iteration, ID calculation, argument access and computation all
run in native code.

## 3. Execution model

**POLICY** Parallelize one operator across native workers and vectorize within
each worker. Work may be repartitioned from the source grid when the semantics
permit. A persistent worker pool receives native work ranges and is reused across
calls within one process, together with its workspaces. Cross-worker dependencies
use explicit stages, synchronization and merges. Validate coverage, tails,
ownership, visibility and repeated calls at 1/2/4/8 workers. Representative
multi-worker cases must spread useful work across workers, and applicable matrix
cases must execute real IME instructions; both observations are bound to the
same prepared run, case and executable.

**UNKNOWN** Physical A100 core IDs, enablement interface, topology, affinity and
cache behaviour. QEMU guest threads do not identify them; discover them on the
board during porting. Do not assume example core IDs.

## 4. Input and numeric contract

**POLICY** `ops/` is the corpus. Its entry documents (`ops/AGENTS.md`,
`ops/README.md`) say what is input: operator files are `ops/suite/dev/*.py` and
`ops/suite/perf/*.py`; `harness/`, `tests/`, `target/` and `docs/` are not
operators. The correctness sample is in `dev` and the performance sample is in
`perf`. Both groups participate in correctness validation. Enumerate cases with
the corpus harness and record its totals from that enumeration.

@CORPUS_FACT@

**POLICY** Preserve every supplied case and comparison policy. Integer, index and
boolean outputs are exact; floating-point outputs stay within each case's declared
tolerance. Never change a reference, tolerance or case to obtain a pass.

**POLICY** Where low-precision or quantized operators appear in the corpus,
follow the corpus contract (`ops/README.md` and each operator's reference):
for packed int4 inputs, signed int4 values are stored two per `uint8` byte, low
nibble first, two's complement, packed row by row along K (odd-K padding is not
a logical value and must be ignored). Mixed int8-activation/int4-weight cases
may unpack weights onto an int8 matrix path; do not claim a native mixed
instruction without a sourced, executed one.

## 5. Toolchain and execution endpoints

@TOOLCHAIN_FACT@
- cross toolchain `spacemit-com/toolchain` v1.1.2 — `riscv64-unknown-linux-gnu-gcc`
  14.3.0, binutils assembler and linker, glibc sysroot;
- `spacemit-com/spine-mlir` LLVM build `f6ded0be` (assembler/disassembler use is
  allowed; it must not replace this compiler's lowering);
- `jdsk-qemu` 10.0.2 user-mode `qemu-riscv64` with
  `-cpu max,vlen=1024,elen=64,vext_spec=v1.0`.

**POLICY** QEMU executes the compiler's native target program. References are
computed on the host by the corpus harness (NumPy); host execution of a kernel
never stands in for generated RISC-V execution. The corpus harness plugs a
compiler in through a device: `python3 ops/harness/run_cases.py --device qemu`
uses `a100_support.native_device:make_device`, which compiles through
`A100_COMPILER_FACTORY=module:factory` and runs the program under QEMU.

## 6. Validation hierarchy

**POLICY** Validate the execution environment first; then compile, execute and
compare the actual generated operators over the complete input set. Environment
probes and reference audits do not certify the compiler. Keep source-bound
multi-worker and matrix-instruction observations in the prepared full regression.
No timing or speedup evidence is required to finish.

## 7. Unknowns and assumptions

**UNKNOWN** QEMU timing, thread placement and cache effects say nothing about the
board.

@BF16_GAP_FACT@

**POLICY** Previous compiler projects and snapshots on this host
(@PRIOR_COMPILERS@ and any other project) are not inputs: do not read, copy or
import their compiler code. The corpus's validation reports describe an old
compiler, not this one.

## 8. Compiler requirements

**POLICY** *The language.* The input language is the subset the corpus
declares, construct by construct and parameter by parameter
(`ops/docs/API_INVENTORY.md` is the corpus's own inventory) — not only the calls
this corpus happens to make. Record the declared surface with `api-spec` and
account for it in `FRONTEND_COVERAGE.json`: every construct is implemented, with
the parameters it covers named, or `declared-unsupported` with a refusal witness
(a command that must fail with a located compile-time diagnostic). A silent wrong
answer is worse than a refusal.

**POLICY** *No corpus fitting.* The corpus is a sample of the language. No
operator-, kernel- or file-name dispatch below the frontend, no per-operator
table or code path, no pasted kernel, no precomputed answer, no reference
fallback. A new legal kernel compiles through the declared language features; a
feature gap is fixed once, for every operator that uses it.

**POLICY** *Structure.* The plan declares the architecture before any
implementation (`COMPILER_ARCHITECTURE.md`, `ARCHITECTURE_CONSTRAINTS.json`) and
an independent review approves it. It contains:
- a hand-written IR with two or three persistent levels — a semantic IR that
  keeps types, signedness, shapes, masks and effects, a lower machine-level IR,
  optionally one between — each with a verifier, a printer and round-trip or
  structural tests;
- a pass infrastructure at every level: a pass manager with a declared order,
  analyses with an invalidation protocol, passes that can each be switched off
  and counted;
- the analyses the transformations consume (CFG, dominators, loops, liveness,
  and dependence/alias information wherever legality depends on it);
- the basic optimizations of the project scope as ordinary passes, with positive
  and refusal tests;
- a native backend: instruction selection as a table over semantic patterns,
  register allocation correct under pressure (spill and reload), stack layout,
  calling convention, RVV and IME lowering from the cited specifications;
- a complete-program driver and a common runtime (section 3), with one entry
  point that compiles and caches complete programs; the cache key covers
  everything that affects generated code and never stores answers;
- one module, one responsibility; the emitter makes no decisions.
- the compiler lives in its own package with its drivers under `tools/`;
  `a100_support/` (device adapter, QEMU runner, environment lock) is reused as
  shipped, and the package's `module:factory` is what `A100_COMPILER_FACTORY`
  names.

**POLICY** *Depth.* `ARCHITECTURE_CONSTRAINTS.json` declares `depth_components`
for all ten components — frontend, ir, analysis, midend-passes, backend,
emitter, autotuner, cost-model, verifier, runtime-driver — each targeting at
least L3 (an exclusion needs a written reason). Each level names a capability
proven by a required behaviour property whose witness fails when the mechanism
is disabled, kept a unit-level check; plus one required property with role
`no-operator-name-dispatch`. The ladder method is the `compiler-planning`
skill's. Line counts are never a goal.

**POLICY** *Tests.* The compiler's tests are deliverables under `tests/`, run
through a suite runner with a fast default tier and an explicit full tier for
acceptance and final validation. One-off reproductions stay out of the project
tree.

## 9. Completion

**POLICY** The run is complete when, for every operator `ops/` declares as
input, in every group: it compiles through the full pipeline and builds with the
declared tools, and its native program runs under QEMU for every declared shape
and dtype and passes the harness comparison. In addition, every depth level due
by G8 is reached, and the required multi-worker and IME observations are bound
to the same prepared run, case and executable.

**POLICY** Only executed-and-compared counts; "generated" or "built" is not a
pass, and a result describes only the revision it ran at. Prepare the full
manifest before a full run (`regression-prepare`) and record the per-case report
after it (`regression-record`). An operator that does not compile or verify is
unfinished work, never a documented limitation: no prefix, subset or excluded
operator, and never a relaxed comparison policy.

## Target pack

- target/sources/k3-cpu.md
- target/sources/ime-v0.6.md
- target/sources/images
- target/SOURCES.json

These are the original vendor bytes with immutable revisions and SHA-256
identities. Read the cited original before recording a Fact; other chips and
performance chapters do not expand this project's requirements.
@TARGET_PACK_EXTRA@
