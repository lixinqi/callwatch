"""Optional eager PyTorch adapter. Imported only when explicitly requested."""

from __future__ import annotations

import weakref
from contextlib import contextmanager

import torch
from torch.overrides import TorchFunctionMode
from torch.utils._python_dispatch import TorchDispatchMode

from ..operators import attention, gemm
from ..watched import Plugin


def tensor_info(t):
    shape = list(t.shape)
    return {
        "type": "Tensor",
        "shape": shape,
        "dtype": str(t.dtype),
        "device": str(t.device),
        "stride": list(t.stride()) if t.layout == torch.strided else None,
        "logical_bytes": t.numel() * t.element_size(),
    }


class TorchPlugin(Plugin):
    """Map forward calls to named modules, optionally observe dense work."""

    def __init__(self, model=None, *, operators=False, modules=True):
        self.modules = {}
        self.operators = operators
        self.track_modules = modules
        if model is not None:
            self.register(model)

    def register(self, model):
        for path, module in model.named_modules(remove_duplicate=False):
            key = id(module)
            if key not in self.modules or self.modules[key][0]() is not module:
                self.modules[key] = (weakref.ref(module), [])
            self.modules[key][1].append(path or "<root>")

    def _known(self, module):
        info = self.modules.get(id(module))
        return info is not None and info[0]() is module

    def include_forward(self, frame):
        return self.track_modules and self._known(frame.f_locals.get("self"))

    def on_call(self, frame, event):
        if not self.track_modules or frame.f_code.co_name != "forward":
            return
        module = frame.f_locals.get("self")
        if not isinstance(module, torch.nn.Module):
            return
        if not self._known(module):
            self.register(module)
        event["module_paths"] = list(self.modules[id(module)][1])
        event["module_type"] = type(module).__qualname__
        event["instance_id"] = id(module)

    def describe(self, value):
        if self.track_modules and isinstance(value, torch.Tensor):
            return tensor_info(value)
        return None

    @contextmanager
    def recording(self, timeline):
        if self.operators:
            # On torch versions wrapping __torch_dispatch__, its first call
            # lazily imports Dynamo. Keep that probe setup out of global traces.
            if hasattr(_MatrixMode.__torch_dispatch__, "__wrapped__"):
                from importlib import import_module
                import_module("torch._dynamo")
            with _MatrixMode(timeline), _AttentionMode(timeline):
                yield
        else:
            yield

    worker_scope = recording


def _record(timeline, event, func, inputs, estimate):
    # Only record metadata. Never replay ops or copy data to the CPU.
    try:
        info = [tensor_info(t) for t in inputs]
        try:
            work = estimate(*(x["shape"] for x in info))
        except ValueError:
            work = {"operation": "unknown", "logical_flops": None}
        event.setdefault("operators", []).append(
            {"name": func, "inputs": info, "workload": work, "source": "derived"}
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
                    q, k, v, causal=arg(5, "is_causal", False), masked=arg(3, "attn_mask") is not None
                ),
            )
        return result
