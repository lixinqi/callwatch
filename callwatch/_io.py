"""Bounded, value-free snapshots for the first recorded invocation of each function."""

from __future__ import annotations

import dis
import sys
from inspect import CO_VARARGS, CO_VARKEYWORDS
from itertools import islice

_MAX_ITEMS = 8
_MAX_DEPTH = 2


def describe(value, depth=0):
    """Inspect builtins and Tensor metadata only. Never format arbitrary values."""
    cls = type(value)
    result = {"type": type.__dict__["__name__"].__get__(cls)}
    try:
        if cls is list or cls is tuple or cls is dict:
            result["length"] = len(value)
            if depth < _MAX_DEPTH:
                items = value.values() if cls is dict else value
                result["items"] = [
                    describe(item, depth + 1) for item in islice(items, _MAX_ITEMS)
                ]
        elif cls is str or cls is bytes:
            result["length"] = len(value)
        else:
            # Do not import torch or probe arbitrary objects for shape properties.
            torch = sys.modules.get("torch")
            tensor = vars(torch).get("Tensor") if torch is not None else None
            if tensor is not None and (
                cls is tensor
                or any(base is tensor for base in type.__dict__["__mro__"].__get__(cls))
            ):
                shape = list(value.shape)
                if all(type(dim) is int for dim in shape):
                    result["shape"] = shape
                result["dtype"] = str(value.dtype)
                result["device"] = str(value.device)
    except Exception:  # noqa: BLE001 - never propagate tensor inspection failures
        return {"type": result["type"]}
    return result


def inputs(frame):
    code = frame.f_code
    count = code.co_argcount + code.co_kwonlyargcount
    count += bool(code.co_flags & CO_VARARGS)
    count += bool(code.co_flags & CO_VARKEYWORDS)
    if not count:
        return {}
    local = frame.f_locals
    return {
        name: describe(local[name])
        for name in code.co_varnames[:count]
        if name in local
    }


class FunctionIO:
    """Pair the first input snapshot with its exact frame, including recursion."""

    def __init__(self, lock):
        self._lock = lock
        self.pending = {}
        # Code objects compare structurally. Use identity and keep each code
        # alive until stop so a recycled address cannot inherit its sample.
        self._by_code = {}
        self._monitoring = None

    def install(self, monitoring, tool_id):
        self._monitoring = monitoring
        self._tool_id = tool_id
        events = monitoring.events
        monitoring.register_callback(tool_id, events.PY_RETURN, self._return)
        monitoring.register_callback(tool_id, events.PY_YIELD, self._yield)
        monitoring.register_callback(tool_id, events.PY_UNWIND, self._unwind)
        # Unwind is global. Normal exits are enabled locally only while needed.
        return events.PY_UNWIND

    def begin(self, frame, hit):
        """Called under the recorder lock after a stack passes all filters."""
        code = frame.f_code
        key = id(code)
        known = self._by_code.get(key)
        if known is not None:
            hit.io = known[1]
            return

        hit.io = {"inputs": inputs(frame), "outcome": "incomplete"}
        self._by_code[key] = (code, hit.io)
        self.pending[frame] = hit.io
        if self._monitoring is not None:
            events = self._monitoring.events
            self._monitoring.set_local_events(
                self._tool_id, code, events.PY_RETURN | events.PY_YIELD
            )

    @staticmethod
    def link_hits(hits):
        """Resolve references only after native stack merging has finalized indices."""
        first = {}
        for hit in hits:
            if hit.io is None:
                continue
            index = first.setdefault(id(hit.io), hit.index)
            if index != hit.index:
                hit.io_ref = index
                hit.io = None

    def _return(self, code, offset, value):
        self._finish(sys._getframe(1), "return", value)

    def _yield(self, code, offset, value):
        self._finish(sys._getframe(1), "yield", value)

    def _unwind(self, code, offset, exc):
        self._finish(sys._getframe(1), "unwind", None)

    def profile_return(self, frame, value):
        # Profile uses one callback for return, suspension and exceptional exit.
        offset = frame.f_lasti
        op = dis.opname[frame.f_code.co_code[offset]] if offset >= 0 else ""
        if op in ("YIELD_VALUE", "YIELD_FROM"):
            outcome = "yield"
        elif value is None and op not in ("RETURN_VALUE", "RETURN_CONST"):
            outcome = "unwind"
        else:
            outcome = "return"
        self._finish(frame, outcome, value)

    def _finish(self, frame, outcome, value):
        with self._lock:
            snapshot = self.pending.pop(frame, None)
            if snapshot is None:
                return
            if self._monitoring is not None:
                self._monitoring.set_local_events(self._tool_id, frame.f_code, 0)
            if outcome != "unwind":
                snapshot["output"] = describe(value)
            snapshot["outcome"] = outcome

    def close(self):
        with self._lock:
            if self._monitoring is not None:
                mon = self._monitoring
                for frame in self.pending:
                    mon.set_local_events(self._tool_id, frame.f_code, 0)
                for event in (
                    mon.events.PY_RETURN,
                    mon.events.PY_YIELD,
                    mon.events.PY_UNWIND,
                ):
                    mon.register_callback(self._tool_id, event, None)
                self._monitoring = None
            self.pending.clear()
            self._by_code.clear()
