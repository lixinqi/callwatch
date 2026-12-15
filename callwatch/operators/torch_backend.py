"""Optional PyTorch eager observation. No tensor metadata collector required."""

from contextlib import contextmanager
from importlib import import_module

import torch
from torch.overrides import TorchFunctionMode
from torch.utils._python_dispatch import TorchDispatchMode

from ..watched import Plugin
from . import attention, gemm


class OperatorPlugin(Plugin):
    feature = "operators"

    @contextmanager
    def recording(self, timeline):
        # Keep lazy setup of the dispatch wrapper outside the measured window.
        if hasattr(_MatrixMode.__torch_dispatch__, "__wrapped__"):
            import_module("torch._dynamo")
        with _MatrixMode(timeline), _AttentionMode(timeline):
            yield

    worker_scope = recording


def _record(timeline, event, func, inputs, estimate):
    # Only record metadata. Never replay ops or copy data to the CPU.
    try:
        try:
            work = estimate(*(tuple(t.shape) for t in inputs))
        except ValueError:
            work = {"operation": "unknown", "logical_flops": None}
        event.setdefault("operators", []).append(
            {"name": func, "workload": work, "source": "derived"}
        )
    except Exception:  # noqa: BLE001 - keep the actual operator result
        timeline.errors["operator_metadata"] += 1


class _MatrixMode(TorchDispatchMode):
    def __init__(self, timeline):
        super().__init__()
        self.timeline = timeline
        self.ops = {
            torch.ops.aten.mm.default: 0,
            torch.ops.aten.bmm.default: 0,
            torch.ops.aten.addmm.default: 1,
            torch.ops.aten.baddbmm.default: 1,
        }

    def __torch_dispatch__(self, func, types, args=(), kwargs=None):
        offset = self.ops.get(func)
        event = self.timeline.current_event() if offset is not None else None
        result = func(*args, **(kwargs or {}))
        if event is not None:
            _record(self.timeline, event, str(func), args[offset : offset + 2], gemm)
        return result


class _AttentionMode(TorchFunctionMode):
    def __init__(self, timeline):
        self.timeline = timeline

    def __torch_function__(self, func, types, args=(), kwargs=None):
        kwargs = kwargs or {}
        if func is not torch.nn.functional.scaled_dot_product_attention:
            return func(*args, **kwargs)
        event = self.timeline.current_event()
        # SDPA may decompose into bmm: count the logical operation only once.
        with self.timeline.pause_operators():
            result = func(*args, **kwargs)
        if event is not None:

            def arg(index, name, default=None):
                return args[index] if index < len(args) else kwargs.get(name, default)

            inputs = [arg(i, k) for i, k in enumerate(("query", "key", "value"))]
            _record(
                self.timeline,
                event,
                "scaled_dot_product_attention",
                inputs,
                lambda q, k, v: attention(
                    q,
                    k,
                    v,
                    causal=arg(5, "is_causal", False),
                    masked=arg(3, "attn_mask") is not None,
                ),
            )
        return result
