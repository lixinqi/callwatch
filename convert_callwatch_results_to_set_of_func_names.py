"""Convert a callwatch JSON report to a set of function-name stacks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Set, Tuple

Stack = Tuple[str, ...]
StackSet = Set[Stack]


def _coerce_report(result: Any) -> Mapping[str, Any]:
    if isinstance(result, Mapping):
        return result
    if isinstance(result, str):
        path = Path(result)
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return json.loads(result)
    if isinstance(result, Path):
        return json.loads(result.read_text(encoding="utf-8"))
    raise TypeError(
        "callwatch result must be a parsed JSON object, a JSON string, or a path to a JSON file"
    )


def convert_callwatch_results_to_set_of_func_names(result: Any) -> StackSet:
    """Return the set of stacks in a callwatch/1 JSON report.

    Each stack is a tuple of frame function names ordered from outermost to
    innermost, matching ``hits[].frames[].function``.  ``result`` may be a
    parsed report, a JSON string, or a path to a JSON report file.
    """
    report = _coerce_report(result)
    hits = report.get("hits")
    if not isinstance(hits, list):
        raise ValueError("callwatch result has no hits array")

    stacks: StackSet = set()
    for index, hit in enumerate(hits):
        frames = hit.get("frames") if isinstance(hit, Mapping) else None
        if not isinstance(frames, list) or not frames:
            raise ValueError(f"callwatch hit {index} has no frames array")
        names = []
        for frame_index, frame in enumerate(frames):
            function = frame.get("function") if isinstance(frame, Mapping) else None
            if not isinstance(function, str):
                raise ValueError(
                    f"callwatch hit {index} frame {frame_index} has no function name"
                )
            names.append(function)
        stacks.add(tuple(names))
    return stacks
