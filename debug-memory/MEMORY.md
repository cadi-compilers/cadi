# Debug memory

Rendered from `memory.json`.  Advisory only: a match is a hypothesis, not
proof.  Retrieval keys are target-independent; project paths, revisions
and prompts are provenance only.

- version: 118
- entries: 34

| ID | Outcome | Stage | Interface class | Failure kind | Features |
|---|---|---|---|---|---|
| DM0001 | candidate | other | pointer_index | timeout | pointer |
| DM0002 | candidate | other | pointer_index | crash | loop, pointer, mask, scalar |
| DM0003 | rejected | lowering | pointer_index | other | loop, pointer, scalar |
| DM0004 | rejected | runtime | pointer_index | other | loop, pointer, scalar |
| DM0005 | rejected | other | phi_scope | crash | loop |
| DM0006 | verified | other | dtype_width | other | loop |
| DM0007 | verified | lowering | pointer_index | wrong_result | loop, pointer, mask |
| DM0008 | candidate | lowering | pointer_index | wrong_result | broadcast, pointer, scalar |
| DM0009 | candidate | frontend | pointer_index | other | pointer, scalar |
| DM0010 | candidate | frontend | pointer_index | wrong_result | broadcast, pointer, scalar |
| DM0011 | verified | other | pointer_index | wrong_result | loop, pointer, scalar |
| DM0012 | verified | other | pointer_index | other | pointer, mask, scalar |
| DM0013 | candidate | lowering | pointer_index | other | pointer, mask, scalar |
| DM0014 | rejected | other | pointer_index | other | broadcast |
| DM0015 | rejected | other | pointer_index | crash | — |
| DM0016 | rejected | other | pointer_index | crash | loop |
| DM0017 | rejected | runtime | pointer_index | other | pointer, reduction |
| DM0018 | candidate | interface | pointer_index | crash | mask |
| DM0019 | candidate | frontend | pointer_index | other | pointer, scalar |
| DM0020 | rejected | lowering | mask_lane | other | reduction |
| DM0021 | verified | frontend | pointer_index | other | broadcast, loop, pointer |
| DM0092 | verified | codegen | pointer_index | crash | loop, pointer |
| DM0093 | verified | frontend | pointer_index | other | pointer, scalar |
| DM0094 | verified | frontend | pointer_index | other | broadcast, pointer, mask |
| DM0095 | candidate | codegen | dtype_width | other | loop, reduction |
| DM0096 | verified | codegen | phi_scope | timeout | loop |
| DM0097 | candidate | codegen | pointer_index | timeout | loop, reduction |
| DM0098 | candidate | frontend | pointer_index | other | — |
| DM0099 | verified | other | mask_lane | other | broadcast, loop, scalar |
| DM0100 | candidate | other | pointer_index | wrong_result | mask |
| DM0101 | candidate | codegen | mask_lane | other | loop, mask |
| DM0102 | candidate | codegen | pointer_index | other | loop, mask, scalar |
| DM0103 | candidate | other | mask_lane | other | broadcast, mask, scalar |
| DM0104 | rejected | other | pointer_index | other | loop, mask |

## Details

### DM0001 — cd /tmp && as --64 -o /tmp/par6.o /tmp/par6.s && ld -shared -o /tmp/par6.so /tmp/par6.o -lc -lm && for i in 1 2 3 4 5 6;

- outcome: candidate · stage: other · interface: pointer_index · kind: timeout
- root cause: The join emitter reused pthread_create's argument convention. pthread_create(pthread_t *thread, ...) takes the thread-handle slot by ADDRESS (spawn site is correct), but pthread_join(pthread_t thread, void **retval) takes the handle by VALUE. The emitted code passes &tids[w] (a stack address inside tc_launch's frame) as the pthread_t, so glibc interprets garbage stack memory as a struct pthread: the join typically returns immediately without waiting (or futex-waits forever on a garbage tid field, or frees a bogus descriptor). tc_launch therefore returns while the spawned worker is still running: Python reads stats/y mid-flight (stats=[3,0], err=4097); the still-running worker then dereferences tc_launch's destroyed frame via the args pointer r15 (intermittent SIGSEGV; a late-started worker reads garbage nworkers from 56(%r15) and hits SIGFPE at divq %rcx). The hand-written minimal pools (pool_min2.s, pool_a.s) copied the same broken join sequence, which is why they 'reproduced' the flakiness and misled earlier debugging toward the chunk div.
- fix: In tcpu/backend.py's .Ljoin emission (line 809), change `e.i("movq %rax, %rdi")` to `e.i("movq (%rax), %rdi")` so pthread_join receives the pthread_t VALUE loaded from tids[w] rather than the slot address. Optionally also check pthread_join's return value (should be 0) and record a nonzero return in worker_stats[0]-adjacent diagnostics or trap, so a future ABI slip cannot silently degrade to a race.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG001

### DM0002 — cd /tmp && as --64 -o /tmp/ls2.o /tmp/ls2.s && ld -shared -o /tmp/ls2.so /tmp/ls2.o -lc -lm && timeout 20 python3 -c "
i

- outcome: candidate · stage: other · interface: pointer_index · kind: crash
- root cause: Three compounding defects, all emitted by the same scalar-materialization code, at the address-computation for `x_ptr + row*n_cols` and the store-side `out_ptr + row`: (1) PRIMARY — the scalar offset is added as RAW BYTES with no element-size multiply: instrumented dump proves loadbase(row1) - loadbase(row0) = 100 bytes instead of 100 elements (400 bytes); with random data the kernel reads the wrong rows in-bounds (no valgrind flag) and past the buffer for the last row (the original SIGSEGV), and the out_ptr+row store at byte offset 1 straddles out[0]/out[1] (a 200.0 store at +1 byte produced exactly out[0]=0x48000000=131072.0, byte-level confirmation). Constant test data (all-2.0s) masked the bug because byte offset 100 stayed 4-aligned. (2) `movl`-stored 32-bit scalar slots (-0x16f0, -0x16f8) consumed by 64-bit `addq` without sign-extension, injecting 32 bits of uninitialized stack into pointers (valgrind's 'uninitialised value of size 8'). (3) Nested scalar materialization reuses %eax (clobbering the live base pointer in %rax held for the pending add) and the loop-header cmp reloads spilled n_cols into %ecx, destroying live x_ptr in %rcx (the original wild base was exactly 0x101 = n_cols). The tensor-offset paths in the same file scale correctly, proving the scalar path simply lacks the esz/movslq/liveness treatment.
- fix: In tcpu/backend.py's scalar path for PTR-typed adds: (a) apply the same treatment as ptradd — materialize the integer scalar offset, sign/zero-extend it (movslq/movsxd for i32), multiply by the pointer's element size (imulq $esz), then add to the base; (b) make _mov_from_reg for 4-byte dtypes into 8-byte slots either zero-extend on store or have every 64-bit consumer reload via movslq, so no half-initialized slot is ever added to a pointer; (c) stop reusing %rax/%ecx as scratch across nested scalar() materializations when the outer expression still holds a live value in them — spill operands to their slots first and reload the base after all nested materializations (the loop-header cmp reload into %ecx must pick a non-live scratch or reload the loop var side instead).
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG002

### DM0003 — cd /project && timeout -k 5 90 python3 -c 'import sys,numpy as np;sys.path[:0에=[".","ops"];import tcpu.stubs as s;s.inst

- outcome: rejected · stage: lowering · interface: pointer_index · kind: other
- root cause: The frontend represents `ori_X_y = tl.load(X_ptr + y)` as a lazy scalar dereference, and backend scalar() materializes that dereference on first use. Because ori_X_y is not consumed until the scalar target-gradient calculation after the vector gradient loop, the backend emits the aliased load after the vector stores. The generated assembly proves the ordering: a gradient store through the X_ptr-derived pointer occurs at line 1017 (`movl %eax,(%rcx)`), while the load corresponding to ori_X_y occurs later at line 1080 (`movss (%rax),%xmm0`). Since X_ptr and the output gradient buffer are the same allocation, the later load observes the already-updated target element instead of the original input value. Region memo restoration and pointer preservation do not fix this because they only control slot identity/materialization availability; they do not encode the required memory-order dependency between a scalar load and an aliased store.
- fix: Change the scalar/IR contract so side-effecting scalar dereferences are evaluated and stored at their source point, or otherwise carry an explicit memory dependency through lowering. In practice, materialize scalar `deref` values when the frontend lowers the assignment or emit an explicit ordered scalar-load statement before subsequent aliased stores; do not defer `deref` emission through first-use scalar memoization. Preserve the resulting scalar slot across if/return lowering and branch-phi handling, while retaining the existing generalized memo and pointer fixes. Add no operator-name special case.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG003

### DM0004 — cd /project && python3 tools/sweep.py --tier smoke --op grouped_mm_kernel.py --timeout 45 && python3 tools/sweep.py --ti

- outcome: rejected · stage: runtime · interface: pointer_index · kind: other
- root cause: The grouped kernels contain nested runtime loops. The outer grouping loop carries values such as tile_idx, last_problem_end, and group_start; the inner work-distribution loop also carries tile_idx. Backend._emit_for registers loop-carried values in the global name-based map phi_named, but _memo_snapshot/_memo_restore only save scalar/tensor materialization maps and do not save or restore phi_named or loop_var_slot. Consequently, entering the inner loop replaces the outer tile_idx binding with the inner loop's current slot. After the inner loop exits, subsequent outer-loop conditions and updates resolve tile_idx through the stale inner binding. The generated assembly consequently processes the first group but does not correctly dispatch later groups. This is a generalized nested-loop SSA/phi scoping defect, not a block-pointer store or bfloat16-marshalling defect.
- fix: Make loop-carried phi bindings lexically scoped. Extend the backend region snapshot/restore contract to include phi_named and loop_var_slot, or replace name-only lookup with loop-tagged phi identities throughout scalar() and tensor(). On entering _emit_for, install bindings keyed by the current loop tag; on exit, restore the parent loop bindings before emitting the enclosing loop's continuation. Ensure nested loops carrying the same source variable name, especially tile_idx, cannot alias each other's cur slots. Add explicit validation that every phi_ref resolves to the nearest active loop tag. Do not add grouped-GEMM or operator-name checks.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG004

### DM0005 — cd /project && python3 tools/sweep.py --tier smoke --op grouped_mm_kernel.py --timeout 45. Current checkout result: ran=

- outcome: rejected · stage: other · interface: phi_scope · kind: crash
- root cause: The snapshot/restore change correctly preserves lexical parent bindings, but _emit_for now suppresses the inner loop result for every name collision: `if name not in memo_snap[5]: self.phi_named[name] = slot`. This treats a reused carried name such as tile_idx as a nested lexical shadow, although the source program uses the same mutable loop-carried variable and intentionally updates it inside the inner runtime loop. The inner loop therefore increments its private tile_idx slot, but the enclosing loop continues reading the old outer tile_idx slot. Group dispatch stops progressing correctly after the first assigned group/tile. The generalized contract is not merely to restore bindings; it must distinguish lexical binding scope from source-variable state flow and merge a nested loop's final carried value back into the enclosing binding when the name is reused.
- fix: Implement explicit loop-carried value merging for reused names. When _emit_for creates a nested phi for a name already present in the enclosing phi environment, either reuse the enclosing current slot for that carried variable or allocate a nested slot plus emit a guarded copy of the nested final slot back to the enclosing slot on the path where the inner loop executes. Preserve the enclosing value when the inner loop has zero iterations. Apply the same rule to scalar, tensor, and block-pointer offset phis, using loop tags/identity rather than only names to resolve references. Keep loop_var_slot lexical and restore it normally; only the carried value itself should flow back. Do not add grouped-GEMM-specific logic.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG005

### DM0006 — cd /project && python3 tools/sweep.py --tier smoke --op grouped_mm_kernel.py --timeout 45. A minimal discriminator is gr

- outcome: verified · stage: other · interface: dtype_width · kind: other
- root cause: _emit_if snapshots memoization state only once at region entry, emits the then branch, and then emits the else branch without restoring the branch-entry memo state. A tensor such as `c`, defined before the conditional but lazily materialized at its first store, is materialized while generating the then branch and marked in tensor_done. While generating the else branch, backend.tensor(c) therefore emits no producer and reuses the same stack slot. At runtime, when the condition is false, control skips the producer in the then arm but the fallback store reads its unwritten slot and writes zeros or garbage. Restoring memo state only after both arms is too late. The reported outer-loop backedge is not corrupt: the observed slots map to group_start <- group_end, group_end <- group_end, tile_idx <- updated tile_idx, and last_problem_end <- current_problem_end.
- fix: Give sibling conditional arms independent lazy-materialization environments. After condition and phi-current-slot setup, capture a branch-entry snapshot. Emit the then arm from that snapshot, save only its phi-result effects, restore the branch-entry snapshot, and then emit the else arm. Finally restore the enclosing region snapshot and publish merged phi result slots. Do not duplicate or move side-effecting memory operations across branches, and do not add kernel-specific checks.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG006

### DM0007 — cd /project && python3 tools/sweep.py --tier smoke --op forward_pass_chunks.py --timeout 45 && python3 tools/sweep.py --

- outcome: verified · stage: lowering · interface: pointer_index · kind: wrong_result
- root cause: The frontend represents pointers such as a_ptr, ac_ptr, ga_ptr, and gsa_ptr as pointer tensors with a stable ptrvec base. Each runtime-loop update creates a ptradd whose base is the current carried pointer and whose second operand is only the per-iteration stride increment. In backend._emit_for, the pointer-phi path handles the after value by copying only after.op.args[1] into the phi slot. It discards the carried base pointer's existing index, so the next iteration does not receive the cumulative pointer offset. Forward execution therefore addresses only the first or an incorrect later chunk, while backward execution combines the same defect with reverse/negative pointer updates and can generate invalid addresses that corrupt heap metadata. This is a generalized pointer-phi representation mismatch, not a reshape, dynamic-shape, mask, or operator-specific defect.
- fix: Make pointer-phi lowering carry a normalized cumulative index representation. When lowering an after pointer, recursively flatten ptradd/ptrvec expressions relative to the stable pointer base and materialize `current_phi_index + after_offset` before committing the back-edge value. Alternatively, carry the full pointer tensor/address consistently, but do not store only the immediate ptradd offset. Apply the same composition to positive and negative scalar increments, preserve element-size scaling, and retain mask/address generation from the normalized cumulative index. Add validation that a carried pointer's after expression has the same stable base and that all offset dimensions are merged before the next iteration.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG007

### DM0008 — cd /project && python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py --timeout 45. Min

- outcome: candidate · stage: lowering · interface: pointer_index · kind: wrong_result
- root cause: The initial state is loaded through a chained pointer expression combining a scalar base offset and two broadcasted tensor offsets: `h0 + i_nh * K * V + o_k[:, None] * V + o_v[None, :]`. The frontend represents this as nested ptrvec/ptradd tensors. The backend materializes the nested pointer expression as an address tensor, then applies the subsequent offset using the ptradd element-size path. The resulting address/index composition does not preserve the complete multidimensional element offset for the K-by-V state tile, so h0 values are read from incorrect locations. Zeroing h0 removes the faulty input and makes the rest of the recurrent computation match. This is a generalized chained pointer-tensor/broadcast-index lowering defect, not a fused-recurrent or dtype-specific issue.
- fix: Normalize chained pointer-tensor arithmetic before backend emission into one stable scalar base plus one cumulative element-index tensor. Flatten nested ptrvec/ptradd expressions recursively, broadcast each offset to the final result shape with its correct axis placement, sum the offsets in element units, and emit exactly one scaled address calculation. Do not materialize an intermediate pointer address and then reinterpret it as an index for a later ptradd. Preserve pointer element dtype and apply element-size scaling exactly once. Add the same normalization for loads and stores, including masked multidimensional tiles and both row-major state layouts.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG008

### DM0009 — cd /project && python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py --timeout 45. Min

- outcome: candidate · stage: frontend · interface: pointer_index · kind: other
- root cause: The new _ptr_tensor_arith flattening does not eliminate the nested pointer at the consumer boundary. The final h0 expression can still be represented as ptradd(base_t=ptrvec(...), offset=...). In _decompose_ptr, the ptradd case returns `base_t` directly as the load base and returns only its immediate offset. When base_t is itself a ptrvec, the frontend therefore lowers the load as a load from a materialized 8x1 pointer tensor followed by an expand/copy, instead of recursively combining the ptrvec index with the ptradd offset and returning the original scalar pointer base. The backend is then correctly emitting the IR it receives; the stale/intermediate pointer originates from this frontend decomposition contract.
- fix: Normalize pointer expressions recursively in _decompose_ptr before constructing load/store IR. For ptradd, recursively decompose its base; if the base yields `(root_scalar, base_index, elem)`, broadcast base_index and the ptradd offset to the final shape, add them in element-index space, and return `(root_scalar, cumulative_index, elem)`. Apply the same normalization to ptrvec/ptradd chains and preserve the pointer element dtype. Then _tl_load and _tl_store must receive a scalar pointer base plus one final index tensor; no pointer-valued expand/gather should be needed for chained pointer arithmetic. Keep this as a general pointer-expression normalization rule with no kernel checks.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG009

### DM0010 — cd /project && python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py --timeout 45. Min

- outcome: candidate · stage: frontend · interface: pointer_index · kind: wrong_result
- root cause: The pointer base is now scalar and the cumulative offset has the correct final shape, but the cumulative index is still built from intermediate broadcast tensors whose source-axis placement is not preserved through generic expansion. The h0 expression combines an (8,1) row term and a (1,8) column term. The current normalization uses ordinary shape expansion for these operands, so the backend receives an intermediate materialization rather than an explicit axis-aware index expression. The resulting flat index does not consistently represent `row * V + col`, causing nonzero h0 elements to be read from incorrect locations. Zero h0 hides the defect because the bad addresses read zeros only in the semantic result path.
- fix: Represent cumulative pointer offsets with explicit axis-aware broadcast nodes before addition. When combining offsets shaped (8,1) and (1,8), preserve their source-axis placement and emit a single final (8,8) index whose flat value is the sum of the row-stride and column-stride terms. Do not rely on generic left-padding expansion for pointer-index composition. Add a frontend normalization invariant that a pointer load receives one scalar base and one index tensor, and that every index lane is computed from the original offset axes without an intermediate pointer tensor.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG010

### DM0011 — cd /project && python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py --timeout 45. Min

- outcome: verified · stage: other · interface: pointer_index · kind: wrong_result
- root cause: The frontend normalization is now reached and produces the expected logical pointer form. The remaining failure is in the generic tensor materialization path for the offset expression: the final (8,8) index is composed from axis-aware expand nodes, but its intermediate integer tensors are emitted through the ordinary expand/gather-copy machinery and then consumed by the load address loop. The address calculation therefore does not preserve the intended row-major flat index for the composed `(o_k[:, None] * V) + o_v[None, :]` expression. This is an integer index-tensor lowering defect, not pointer-chain decomposition, pointer-phi state, dtype conversion, or recurrent state-update logic.
- fix: Introduce a generalized index-expression lowering path for integer offset tensors used in pointer loads/stores. Preserve explicit axis placement through expansion, flatten the final expression directly into the destination shape, and emit the cumulative row-major index without relying on a sequence of memoized intermediate expand copies. Ensure each lane computes `row * stride_row + col * stride_col`, with integer width and no element-size scaling until the final address calculation. Apply this to all integer tensor expressions used as pointer offsets, not only h0 or this kernel.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG011

### DM0012 — cd /project && timeout -k 10 240 python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py

- outcome: verified · stage: other · interface: pointer_index · kind: other
- root cause: The normalized load IR has the correct scalar base/index shape, but the scalar base is itself a pointer-valued ScalarOp add (`h0 + i_nh * K * V`). The backend materializes this pointer value independently before the tensor load. That address-generation path does not carry the typed pointer element contract through the derived scalar pointer value in the same way as the final tensor load; the base offset is therefore formed in a different coordinate/width domain from the cumulative tensor index. The final load then adds the correctly shaped index to an incorrectly materialized base. For the first program the base offset is zero, but the h0 tile is still affected by the derived-pointer materialization path; zero h0 masks the bad address/data dependency.
- fix: Unify scalar and tensor pointer address formation behind one typed element-index lowering routine. Lower a derived scalar pointer add as a base pointer plus an element offset, preserving the pointer's element dtype and applying element-size scaling exactly once; preferably carry the scalar base offset into the load IR and emit one final address calculation rather than materializing a derived pointer slot first. Ensure the same routine is used for scalar pointer expressions consumed by vector/tensor loads and for ordinary scalar dereferences. Do not change widths alone and do not add operator-specific logic.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG012

### DM0013 — cd /project && timeout -k 5 180 python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py

- outcome: candidate · stage: lowering · interface: pointer_index · kind: other
- root cause: The current frontend patches are reached: the load has a scalar root pointer and a cumulative (8,8) offset, and the backend preserves 64-bit offsets. However, the cumulative offset is still lowered as a general tensor expression containing scalar_bcast/expand nodes. The generic elementwise/gather pipeline materializes those nodes into stack tensors, while the final load consumes their flat slots as if their layout were already the load's row-major layout. The resulting h0 lane offsets are not the intended `row * V + col` values even though the IR shapes and pointer base look correct. This explains why scalar-base decomposition and offset width changes have no effect and why zero h0 masks the failure.
- fix: Introduce a dedicated generalized element-index lowering representation for pointer offsets rather than lowering pointer indices through ordinary value tensors. Preserve each affine term as `(source tensor, axis placement, stride)` and emit the final lane index directly in the load/store address loop: compute row and column coordinates from the destination lane, multiply by their element strides, add all terms, then apply element-size scaling exactly once. Use this representation for any multidimensional pointer offset, while retaining ordinary tensor materialization for non-address values. Do not add fused-recurrent-specific logic.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG014

### DM0014 — cd /project && timeout -k 5 45 python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py -

- outcome: rejected · stage: other · interface: pointer_index · kind: other
- root cause: _emit_index_expr handles axes metadata only when the input and output ranks are equal: `if axes is not None and len(ish) == len(osh)`. When rank grows, it ignores axes and falls through to generic left-padding. Thus `(BK,) -> (BK,1)` with axes=[1] is incorrectly interpreted as `(1,BK)`. The row offset is read using the column coordinate, so the h0 address becomes wrong. The ordinary _emit_gather_copy implementation already distinguishes same-rank broadcasting from insertion of new axes; the new evaluator omitted that second case.
- fix: In _emit_index_expr, implement rank-growing axes handling exactly as _emit_gather_copy does: iterate output dimensions, assign stride 0 to inserted axes, and consume source dimensions in order for all other axes. For `(N,)` with axes=[1], produce logical dimensions `[N,1]` and strides `[1,0]`; for axes=[0], produce `[1,N]` and `[0,1]`. Prefer extracting this mapping into one shared helper used by both emitters to prevent semantic drift.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG015

### DM0015 — cd /project && timeout -k 5 60 python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py -

- outcome: rejected · stage: other · interface: pointer_index · kind: crash
- root cause: The new evaluator computes source coordinates for expand nodes using a shared `%ecx` lane register and emits the quotient/remainder sequence as a compound assembly string: `xorl %edx, %edx; divl %esi`. This emission is not represented as two independent assembler instructions by the backend line emitter. In the generated artifact, the divisor operation is not reliably emitted/executed as part of the intended coordinate sequence, so the source flat coordinate remains the destination lane rather than the quotient/remainder-mapped source coordinate. For a rank-growing expand from an 8-element tensor into an 8x8 tensor, lanes above 7 then address beyond the source stack slot, producing the observed SIGSEGV.
- fix: Emit each assembly instruction as a separate emitter line: issue `xorl %edx, %edx` and `divl %esi` with separate `e.i(...)` calls. Do the same for every compound instruction string introduced by _emit_index_expr. Add an internal range assertion in the evaluator design: after coordinate decomposition, the computed source flat index must be bounded by the source tensor element count for every expand node. Keep the axis-aware direct evaluator generalized and avoid kernel-specific logic.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG016

### DM0016 — cd /project && timeout -k 5 60 python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py -

- outcome: rejected · stage: other · interface: pointer_index · kind: crash
- root cause: The direct evaluator still materializes expand operands with `self.tensor(inner)` and then emits its own coordinate-based load from that slot. This creates two independent flat-layout interpretations for the same expression: the ordinary tensor emitter materializes the inner value using its normal result loop, while _emit_index_expr remaps the same value using a second coordinate calculation. For nested/rank-growing expansions, the slot being indexed is not guaranteed to be the source tensor layout assumed by the direct evaluator. The resulting source index can exceed the actual materialized slot or be interpreted against the wrong layout, causing the native SIGSEGV. The div instructions are now valid; the unsafe contract is the direct evaluator indexing an independently materialized tensor without a guaranteed source-layout/shape invariant.
- fix: Do not index a separately materialized tensor slot from the direct index evaluator. Either recursively evaluate every index_expr leaf directly in the address loop, or lower each expand node into a verified index-expression node that carries its source tensor and source shape/layout explicitly. For a leaf tensor, require that its slot is materialized in exactly the same flat layout and element count before using lane-based addressing; otherwise reject the form during lowering. The safer generalized implementation is a recursive affine index evaluator that handles arange/splat/mul/add/expand without calling generic self.tensor() for expression leaves.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG017

### DM0017 — cd /project && timeout -k 5 120 python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py

- outcome: rejected · stage: runtime · interface: pointer_index · kind: other
- root cause: Generated code reads stack slots that are only conditionally or lazily written. The affected paths include branch phi/current slots, reduction and index-expression scratch slots, and values whose producer is materialized only on a branch that is not taken. Because frame slots are reused as the backend's value representation, a read-before-write becomes either nondeterministic numeric data or an invalid pointer/index, explaining both flaky chunk_abc outputs and SIGSEGVs in fused-recurrent kernels. The defect is in the backend's storage/lifetime contract, not in any operator's mathematical lowering.
- fix: Establish a generalized frame-slot initialization and dominance invariant. Every allocated slot must be written on every runtime path before any read, or the IR/backend must carry an explicit defined-value/phi initialization. Initialize branch phi slots from the pre-region value before branch emission, initialize scratch slots before conditional use, and ensure lazy producers are materialized on all paths where their consumers execute. Add a debug poison mode that fills every frame allocation with a canary and reports the first read of an unwritten slot; use it to audit _emit_if, _emit_for, reductions, index_expr, masked loads, and returns. Do not add operator-specific initialization.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG018

### DM0018 — cd /project && timeout -k 5 120 python3 tools/sweep.py --tier basic --timeout 30 && timeout -k 5 120 python3 tools/sweep

- outcome: candidate · stage: interface · interface: pointer_index · kind: crash
- root cause: The frame slots are now initialized, so zero-filled storage masks no longer explain the crash. The index_expr evaluator emits an 8-byte integer result per lane, but the generic _emit_load path still derives its operand width and address conversion from the load's offset tensor contract. This leaves the index_expr result exposed to the ordinary offset materialization/scaling path instead of treating it as an already-normalized element index. The address is consequently transformed again at the load boundary, producing invalid h0 addresses despite a valid index_expr calculation.
- fix: Make index_expr a distinct normalized-index contract at the load/store boundary. In _emit_load and store emission, detect an index_expr offset and consume its result directly as an element index: load its 64-bit lane value, do not reinterpret or re-materialize it through the ordinary offset path, and apply element-size scaling exactly once immediately before address formation. Keep ordinary integer tensor offsets on the existing path. Add an IR invariant that index_expr outputs are element indices, not byte addresses.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG019

### DM0019 — cd /project && timeout -k 5 40 python3 tools/sweep.py --tier smoke --op fused_recurrent_gated_delta_rule_fwd_kernel.py -

- outcome: candidate · stage: frontend · interface: pointer_index · kind: other
- root cause: The current IR does not distinguish a normalized element-offset expression from an ordinary tensor value. Consequently, _emit_load receives the cumulative h0 index as a normal tensor, materializes it through the generic tensor pipeline, and then performs generic offset loading/scaling. The backend has no way to know that the offset is already expressed in element units and must be consumed lane-by-lane with exactly one final byte scaling. This is the producer/consumer contract failure; changing individual expand, scalar-pointer, or width paths cannot make the boundary semantics unambiguous.
- fix: Add a generalized IR node/type for normalized element indices, for example `I.TensorOp("index_expr", [idx], {"unit": "elements"})`, and make frontend load/store lowering wrap every pointer offset in that node after decomposition. At backend load/store boundaries, detect the normalized node, evaluate or materialize its lane value as an integer element offset, bypass ordinary pointer/tensor offset interpretation, and apply element-size scaling exactly once immediately before address formation. Keep ordinary tensor offsets on the legacy path. Add a shared helper for load and store address formation so the two boundaries cannot diverge.
- source: source-sha256:c6426038ae2a9c0e2d95ff80fb2944be8b27893e78d1afc85fa6c52aeb316489 · evidence: local-entry:DBG020

### DM0020 — python3 -m tools.case_worker smoke/flaggems/median/median_bool_dim_finish_kernel.py '[3,5,17]' torch.int64; python3 -m t

- outcome: rejected · stage: lowering · interface: mask_lane · kind: other
- root cause: A partial final slot in a 64-bit reduction was combined with the accumulator using addition regardless of the reduction operation. This corrupts signed minimum results; later reductions cannot recover the original values.
- fix: Use the operation-specific combine for every partial slot and preserve the original accumulator when its domain predicate is false. Addition must preserve carry where required; minimum and maximum must preserve signedness. Fix generic reduction lowering and test sum, min and max with partial tails.
- source: git:8fb712a0e1681ab8cc53873802567276e4a8cbee:debug-memory/memory.json#DM0020 · evidence: local-entry:DBG001

### DM0021 — cd /project && timeout 300 python3 -m pytest <path> -q (fails 4). Minimised: python3 -c "import sys; sys.path.insert(0,'

- outcome: verified · stage: frontend · interface: pointer_index · kind: other
- root cause: Three defects in emit_loop's for-loop emission, all violating the frontend's own documented conventions (docstring 'header(iv, iter...) -> body -> latch -> cbr(header | exit)' and the if-handler join convention): (1) the
- fix: LOCAL_FIX, two parts. (A) parse_support.emit_loop (frontend-parse stage): terminate the header with 'br header -> body'; compute nxt at the end of the body and terminate the body with 'br self.cur -> latch' (removing the
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG001

### DM0092 — cd /project && timeout 120 python3 -c "import sys; sys.path.insert(0,'/project'); sys.path.insert(0,'<path>'); import co

- outcome: verified · stage: codegen · interface: pointer_index · kind: crash
- root cause: DotEmitter materializes tile-buffer BASE addresses with 'add64 reg, <frame(buf) operand>' (3 sites: <path>). In this MIR the emitter renders a frame operand as a slot MEMORY reference (_operand -> _slotmem -> '[rsp + off
- fix: LOCAL_FIX in DotEmitter.emit (applied and verified): (1) replace the three 'imul64 reg,4; add64 reg,<frame base>' address formations with 'bufaddr reg, <frame base>, reg, imm 4' (lea) for the B-row load, the A broadcast
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG002

### DM0093 — At revision a3ec790 (working tree; tc/, tests/, tools/ byte-identical to bff0bce, git diff = 0 lines): <code> -> '85 com

- outcome: verified · stage: frontend · interface: pointer_index · kind: other
- root cause: Ordinary feature gaps plus one latent wrong-code bug, all confirmed by reproduction and executed probes: (1) philox class -- tl.philox (philox4x32-10) is not in the frontend's tl-call chain; the probe proves it is pure f
- fix: Adopt the verified patch (below) or its production equivalent: the tl.philox handler as composed is semantically exact (corpus-oracle-verified) but a production version may prefer a mir-level u64 mulhilo (the u64 <path>
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG003

### DM0094 — cd /project && python3 <path> --group flaggems --filter argmin_kernel (deterministic; pre-fix: 2 operators fail, <path>

- outcome: verified · stage: frontend · interface: pointer_index · kind: other
- root cause: A double-unwrap destroys the positional axis. tl.min(x, 1, return_indices=True) dispatches emit_reduce(op, x, args=(1,), kwargs) which delegates to emit_argreduce(op, x, args, kwargs). emit_argreduce line 1 does 'axis =
- fix: In emit_argreduce, replace the re-unwrap of the already-plain axis with type-guarded unwrapping: 'if isinstance(axis, _ConstScope): axis = axis.value; elif isinstance(axis, B.Value): axis = axis.const; axis = axis if axi
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG004

### DM0095 — python3 <path> (undisclosed shape (3,257) — NOT a declared case; BLOCK=128 cannot cover WIDTH=257, a kernel limitation).

- outcome: candidate · stage: codegen · interface: dtype_width · kind: other
- root cause: ReduceEmitter's integer <path> accumulation emits the 3-operand pseudo 'cmp64 acc, acc, elem'. No lower stage implements that form: the emitter's _e_cmp64 renders a bare 'cmp rax, <register>' comparing the accumulator WI
- fix: Applied in the scratch copy (<path>, both ReduceEmitter paths): replace the 3-operand 'cmp64 acc, acc, elem' pseudo with a real <path> accumulation — 'cmp64 acc, elem; cmov<cc> acc, acc, elem' where cc = <path> (<path>)
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG005

### DM0096 — rm -rf <path> && python3 <path> (Executor(workers=1, build_root='<path>'); runner.test on the kkt_solve kernel, case sha

- outcome: verified · stage: codegen · interface: phi_scope · kind: timeout
- root cause: UNRESOLVED — investigation state: (1) The requester's smoking gun is DISPROVEN: spill slot <address> read at <path> and written at <address> is the xor-zeroing idiom ('mov rax,[D]; mov <register>,[D]; xor <register>,rax;
- fix: HYPOTHESIS (unproven — do not apply blindly): audit <module>'s slot assignment and <module>'s layout for the kkt kernel with a def-use-order checker at the MIR level (after regalloc.rewrite + frame.layout, for every 'mov
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG006

### DM0097 — cd /project && python3 <path> (Executor(workers=1, build_root=<path>); runner.test on <module> shape=(2,17,3) dtype=bool

- outcome: candidate · stage: codegen · interface: pointer_index · kind: timeout
- root cause: regalloc.rewrite's vreg→slot mapping is not stable across a vreg's live range. For the final base-add 'add64 <register>, <register>, <register>' (<register> = inp + outer_offset*reduction_size*inner_size, defined BEFORE
- fix: Fix regalloc.rewrite's slot bookkeeping: the vreg→frame-slot mapping must be assigned ONCE per vreg (at its definition) and every subsequent use-load must resolve through the SAME entry for the vreg's entire live range.
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG007

### DM0098 — cd /project && python3 <path> (HEAD 66e7cc0) — deterministic.

- outcome: candidate · stage: frontend · interface: pointer_index · kind: other
- root cause: USE-BEFORE-DEF at the LinearIR level for the elif condition's operands. Proven on k13's LinearIR: the elif header (lblock 2) contains 'srem <register>, <register> -> <register>; srem <register>, <register> -> <register>;
- fix: Make the Linearizer's deferred index-tree materialization dominance-aware (by feature, fixing the whole <path> family): when emitting a conditional region, snapshot the plan-evaluation state at the cbr and <path> it per
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG008

### DM0099 — python3 <path> (the binary-search trace kernel; WIDTH=33, BLOCK=128, 6 static_range steps) — deterministic: kernel le=[6

- outcome: verified · stage: other · interface: mask_lane · kind: other
- root cause: _broadcast_index returns the enclosing eloop's induction variable as the element index for a RANK-0 (scalar) buffer plan: its guard 'if oshape is None or tuple(oshape) == tuple(bshape) or not bshape: return iv' treats an
- fix: APPLIED: _broadcast_index returns None for a rank-0 (empty-shape) buffer plan — its callers already carry the scalar-broadcast path ('if idx is None: idx = const 0' in the _eval_plan 'buf' branch at <module>:1256 and the
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG009

### DM0100 — cd /project && python3 -c "<verify_corpus CHILD protocol> <path> (2,17,19,4,2,16) torch.float16 with Executor(build_root

- outcome: candidate · stage: other · interface: pointer_index · kind: wrong_result
- root cause: PROVEN this session (guard-zone sentinel probe): the kernel READS PAST a numpy input buffer's logical extent — after padding every case buffer with 64-element sentinel guards (65504-filled), the run produced 96 o_ptr ele
- fix: Two-part, by feature. (1) DIAGNOSTIC (the immediate next step): extend the guard-probe to the exact load: dump the LinearIR for flash_varlen_fwd and locate the B-load's mask chain (the varlen <path> compare feeding gmloa
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG010

### DM0101 — python3 <path> at HEAD 961cfa7 — deterministic: o bad <path>, lse bad <path> NaN for (1,15,19,1,1,16,0,0,0); o bad <path

- outcome: candidate · stage: codegen · interface: mask_lane · kind: other
- root cause: At HEAD 961cfa7 the DotEmitter's acc=True path zero-initializes the accumulator registers instead of reading the C tile, so the flash loop-carried acc = tl.dot(P, bV, acc) never accumulates across N-block iterations — th
- fix: Restore the two DBG010-era commits that are missing from HEAD: e33fe5b ([isel] DotEmitter acc=True reads the C tile — has_acc initializes accs[r][v] from &C_tile[g+r, v*16] via the same <path> forms the C stores use, so
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG011

### DM0102 — cd /project && python3 <path> — VERDICT: FAIL; z[bh1] got = want + 3.0 (rows 0..12), diff rows 13..15 = <path> Determini

- outcome: candidate · stage: codegen · interface: pointer_index · kind: other
- root cause: The evidence pattern pins the mechanism: (a) z[bh1] = want + 3.0 EXACTLY on every real row — a constant offset equal to one i_s-decayed block contribution, i.e. the carried i_s scalar entered program 2's first loop itera
- fix: Instrument first (one bounded pass): dump, at the .grid1 head and at each b_z store, the i_s phi slot and the dot <path> buffer contents per program (the <module> probe technique from <path>: <path> probe cells at the .g
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG013

### DM0103 — TC_BUILD_ROOT fresh + ITERS=1 python3 <path> (repro preserved under <path>; copy to <path>/ per the DBG010 practice). Co

- outcome: candidate · stage: other · interface: mask_lane · kind: other
- root cause: UNCONFIRMED — current best hypothesis, unverified: the le_count <path> drops exactly one lane when the compare's threshold (mid) is a carrier-restored broadcast scalar rather than an in-register computed tensor. Everythi
- fix: UNRESOLVED — next bounded unit (the smoke median class, per the 4f2211e hand-off): run the discriminating probe first — compile <module> and dump the per-chunk compare masks (k registers) at the vpcmpud for the iteration
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG012

### DM0104 — TC_BUILD_ROOT=<path> TC_STACK_POISON=const python3 <path> <path> -> bad=<path> (the runner is now committed at <path>, r

- outcome: rejected · stage: other · interface: pointer_index · kind: other
- root cause: The where's selector is an [8,8,2] i1 tensor materialized as a byte image (1 byte per lane, 128 bytes total; each row's 16-lane slice = 16 bytes at byte offset row*16). This session's per-row MIR trace (p4.mir, the secon
- fix: Fix the i1 mask-image stride computation in the subdword <path> store path: the per-row byte offset for a multi-dim i1 image must be the row index multiplied by the FULL inner extent in bytes (the product of the inner di
- source: /project/docs/compiler-agent/DEBUG_MEMORY.json · evidence: invocation:DBG014
