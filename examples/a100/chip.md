# Target: SpacemiT K3 A100 cores only

Knowledge profile: k3-a100
Required execution evidence: resources
Acceptance scope: correctness_only

## Acceptance
Current delivery requires correctness only, with all required multi-worker and
applicable matrix execution evidence. No timings, speedup or performance metrics
are required; proceed from the current full input pass to final validation and
completion without a performance optimization round.

## Functional test environment

Compile the supplied kernels to ELF64 RISC-V executables and run them under
QEMU for functional validation. Record the installed QEMU and cross-toolchain
identities, CPU configuration and extension probes. Keep reference generation
and comparison on the control host; never substitute host execution of the
kernel for generated RISC-V execution.

QEMU guest workers and observed instructions are simulation evidence. They do
not identify physical A100 core IDs, board topology or board performance.
Keep required multi-worker and applicable IME checks bound to the declared
simulation environment. Preserve cases for an unsupported instruction/format
and record the execution gap; a different dtype or host backend cannot pass it.

## Execution Model
Generated computation uses A100 cores exclusively. Multi-core execution is
required, including configurable worker counts and a one-worker baseline.
The eligible core IDs, enablement interface and shared-resource topology are
UNKNOWN until probed on the execution system; do not assume example IDs 8–15.

## Instruction Set
A100 provides RISC-V RVV 1.0 with VLEN=1024 and IME matrix extensions. Applicable
matrix workloads require a real IME path plus scalar/vector paths for other work
and tails. Read the vendor v0.6 specification and archive required sections.

## Registers
Current IME requires LMUL=1 and disallows destination/source overlap. Grouped
destinations and sliding-window operands have additional alignment constraints.
Track implicit operands and floating format controls from the selected instructions.

## Memory
Use sourced per-core and shared budgets. TCM/DMA allocation, usable capacity,
visibility and synchronization interfaces must be verified before adoption.

## ABI
UNKNOWN installed ABI and runtime conventions; inspect the actual target tools.

## Toolchain
UNKNOWN executable compiler/assembler/linker paths and versions. Compile,
disassemble, execute and compare required instruction forms on identified A100 cores.

## Runtime
Use a persistent worker pool with explicit placement and work ownership. Record
actual work intervals, core observations and executed instruction counts. A counter
collection helper or concurrently executed test cases do not prove kernel parallelism.

## Constraints
Only the supplied operator corpus defines language coverage and comparison policies.
Integer/index/boolean outputs are exact; floating tolerance belongs to each case.
Full regression must correlate representative execution observations to the same
run, case and artifact. Resource contract changes require fresh architecture review.
Do not claim hardware execution or measured performance from this template.

## Sources
Vendor CPU manual §8.2 and matrix specification v0.6:
https://github.com/spacemit-com/docs-chip/blob/3ea42a6af47f2595428e2870122829dc5e8fc856/en/key_stone/k3/k3_docs/k3_usermanual/08_cpu.md
https://github.com/spacemit-com/docs-ai/blob/2b3894e983a295ed0278bc625867e0c132e0e259/en/architecture/ime_extension.md

## Target pack

Archive the sections and figures needed by the project with target-fetch.
Only local paths added by acquisition belong in this section.
