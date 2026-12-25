"""Contiguous int32 vector addition; source input for the project compiler."""
import triton
import triton.language as tl


@triton.jit
def add_kernel(A, B, C, N: tl.constexpr, BLOCK: tl.constexpr):
    index = tl.program_id(0) * BLOCK + tl.arange(0, BLOCK)
    a = tl.load(A + index, index < N, other=0)
    b = tl.load(B + index, index < N, other=0)
    tl.store(C + index, a + b, index < N)
