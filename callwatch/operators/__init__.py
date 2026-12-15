"""Logical work estimates. No runtime or device dependencies."""

from math import prod


def gemm(a, b, *, transpose_b=False):
    """Dense matrix multiplication, including broadcast batch dimensions."""
    if len(a) < 2 or len(b) < 2:
        raise ValueError("matrix operands required")
    m, k = a[-2:]
    kb, n = b[-2:][::-1] if transpose_b else b[-2:]
    if k != kb:
        raise ValueError("incompatible K dimensions")
    batch = []
    width = max(len(a), len(b))
    for x, y in zip((1,) * (width - len(a)) + tuple(a[:-2]), (1,) * (width - len(b)) + tuple(b[:-2])):
        if x != y and x != 1 and y != 1:
            raise ValueError("incompatible batch dimensions")
        batch.append(y if x == 1 else x)
    return {
        "operation": "gemm",
        "m": m,
        "n": n,
        "k": k,
        "batch": prod(batch),
        "logical_flops": 2 * prod(batch) * m * n * k,
    }


def attention(q, k, v, *, causal=False, masked=False):
    """Dense QK^T + PV only. Never infer effective sparse or masked work."""
    if len(q) < 3 or len(k) != len(q) or len(v) != len(k):
        raise ValueError("expected [..., heads, tokens, dim]")
    if q[:-3] != k[:-3] or q[-1] != k[-1] or k[:-1] != v[:-1]:
        raise ValueError("unsupported Q/K/V layout")
    h, lq, d = q[-3:]
    hk, lk, dv = v[-3:]
    if not hk or h % hk:
        raise ValueError("incompatible head counts")
    batch = prod(q[:-3])
    dense = 2 * batch * h * lq * lk * (d + dv)
    return {
        "operation": "attention",
        "batch": batch,
        "query_heads": h,
        "kv_heads": hk,
        "query_length": lq,
        "kv_length": lk,
        "head_dim": d,
        "value_dim": dv,
        "causal": causal,
        "masked": masked,
        "dense_flops": dense,
        "logical_flops": None if causal or masked else dense,
    }
