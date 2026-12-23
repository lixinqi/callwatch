"""Convert a callwatch/1 JSON report to StackInfo."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Mapping, Set, Tuple, TypedDict

Stack = Tuple[str, ...]
StackSet = Set[Stack]
Stack2RepeatedCount = Dict[Stack, int]


class StackInfo(TypedDict):
    stacks: StackSet
    stack2repeated_count: Stack2RepeatedCount


def _coerce_report(result: Any) -> Mapping[str, Any]:
    if isinstance(result, Mapping):
        report = result
    elif isinstance(result, Path):
        report = json.loads(result.read_text(encoding="utf-8"))
    elif isinstance(result, str):
        # Parse JSON before treating a string as a path: reports can be longer
        # than the filesystem's filename limit.
        if result.lstrip().startswith(("{", "[")):
            report = json.loads(result)
        else:
            report = json.loads(Path(result).read_text(encoding="utf-8"))
    else:
        raise TypeError("expected a report object, JSON string, or JSON file path")
    if not isinstance(report, Mapping):
        raise ValueError("callwatch report must be an object")
    if report.get("format") != "callwatch/1":
        raise ValueError("expected a callwatch/1 report")
    return report


def convert_callwatch_results_to_set_of_func_names(result: Any) -> StackInfo:
    """Return function-name stacks and their aggregated positive counts.

    Input is a parsed callwatch/1 report, JSON string, or JSON file path.
    Frames remain outermost-first. Hits with the same function-name tuple
    contribute to one count, regardless of file, line, source, or hit index.
    ``stacks`` is exactly the set of keys in ``stack2repeated_count``.
    """
    report = _coerce_report(result)
    hits = report.get("hits")
    if not isinstance(hits, list):
        raise ValueError("callwatch result has no hits array")

    totals: Stack2RepeatedCount = {}
    for index, hit in enumerate(hits):
        if not isinstance(hit, Mapping):
            raise ValueError(f"callwatch hit {index} is not an object")
        frames = hit.get("frames")
        if not isinstance(frames, list) or not frames:
            raise ValueError(f"callwatch hit {index} has no frames array")
        count = hit.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ValueError(f"callwatch hit {index} has an invalid count")
        names = []
        for frame_index, frame in enumerate(frames):
            function = frame.get("function") if isinstance(frame, Mapping) else None
            if not isinstance(function, str):
                raise ValueError(
                    f"callwatch hit {index} frame {frame_index} has no function name"
                )
            names.append(function)
        stack = tuple(names)
        totals[stack] = totals.get(stack, 0) + count

    return {"stacks": set(totals), "stack2repeated_count": totals}
