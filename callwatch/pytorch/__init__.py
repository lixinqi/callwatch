"""Optional eager PyTorch adapter. Imported only when explicitly requested."""

from __future__ import annotations

import weakref
from itertools import islice

import torch

from ..watched import Plugin, arguments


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
    """Collect tensor descriptors and named module paths only."""

    feature = "pytorch"

    def __init__(self, model=None):
        self.modules = {}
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

    def on_call(self, frame, event):
        event["tensor_inputs"] = {
            name: items
            for name, value in arguments(frame)
            if (items := list(_tensors(value)))
        }
        if frame.f_code.co_name != "forward":
            return
        module = frame.f_locals.get("self")
        if not isinstance(module, torch.nn.Module):
            return
        if not self._known(module):
            self.register(module)
        event["module_paths"] = list(self.modules[id(module)][1])
        event["module_type"] = type(module).__qualname__
        event["instance_id"] = id(module)

    def on_return(self, result, event):
        event["tensor_output"] = list(_tensors(result))


def _tensors(value, path=()):
    """Tensor leaves only. Dict positions use insertion order, never keys."""
    if isinstance(value, torch.Tensor):
        yield {"path": list(path), **tensor_info(value)}
    elif len(path) < 2 and type(value) in (list, tuple, dict):
        seq = value.values() if type(value) is dict else value
        for i, item in enumerate(islice(seq, 8)):
            yield from _tensors(item, (*path, i))
