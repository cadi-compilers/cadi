# Measurement and acceptance

## The metric

There is no A100 board in this setup; execution is QEMU (jdsk 10.0.2), whose
wall time does not model the A100. The campaign therefore counts dynamically
executed guest instructions with a TCG plugin
(`tools/qemu_plugins/insn_count.c`, loaded through `QEMU_PLUGIN`, built once
into `~/.cache/compiler-workflow/`):

- **total**: every executed instruction;
- **vector**: OP-V (0x57) and vector loads/stores (0x07/0x27 with width 0/5/6/7);
- **ime**: custom-1 (0x2B), the IME v0.6 encoding space (ime-v0.6.md chapter 8).

`critical_insns` is the busiest **worker** thread's total (vCPU 1 and up; vCPU 0
is the main thread, which also runs dynamic loading and bundle I/O), or vCPU 0
when there is only one thread. Per operator it is summed over the measured
cases, each case at its best thread count among the campaign's `threads`. With
`--bench-shape` only those shapes are scored, and the correctness shapes are
still checked.

The count is deterministic, so one run per configuration suffices and the
threshold needs no noise model. Wall time is recorded (`wall_s`) as an
advisory figure only.

What it does **not** capture: latency, memory and cache behaviour, issue width,
IME throughput. A change that trades instructions for memory traffic can look
better than it is. Say "N% fewer instructions on the critical thread under
QEMU", never "N% faster on A100".

## Acceptance (computed by `opt-check`)

A candidate is `accept-ready` when all hold:

1. every case of the target passes at every measured thread count, under the
   unchanged comparison policies;
2. `critical_insns` improves by at least `threshold_pct` (default 2%) over the
   best accepted result (a repair candidate after a failed final regression only
   has to keep the gain over the baseline);
3. every guard operator that passed before still passes, and none regresses by
   more than `threshold_pct`;
4. nothing under `ops/` or `a100_support/` changed.

Lint findings in compiler code (outside `tests/`, `docs/`, `tools/`) — the
operator's or kernel's name, a bench-shape literal, `mathref`/`opslib`/
`run_cases`/oracle access — turn an otherwise passing candidate into a
`judgment`: accept only with a reason that explains the structural guard.

## Final regression

`opt-finish` runs the corpus runner (`run_cases.py --device qemu`, per operator,
bounded parallelism, resumable) at the final head. Operators with failures are
re-run at the campaign base in a detached worktree; only cases that fail now
and passed (or did not exist) at the base are `new_failures`. Scopes: `full`
(default, the merge criterion), `family` or `guard` for a quick look.
