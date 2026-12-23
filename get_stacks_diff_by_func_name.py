"""Compare StackInfo values using the mean relative difference in call counts."""

from __future__ import annotations

import math
import sys
from typing import Mapping

from convert_callwatch_results_to_set_of_func_names import (
    StackInfo,
    convert_callwatch_results_to_set_of_func_names,
)


def _validate_stack_info(info: StackInfo) -> None:
    if not isinstance(info, Mapping):
        raise ValueError("StackInfo must contain stacks and stack2repeated_count")
    stacks = info.get("stacks")
    counts = info.get("stack2repeated_count")
    if not isinstance(stacks, set) or not isinstance(counts, Mapping):
        raise ValueError("StackInfo requires a stack set and a count mapping")
    if stacks != set(counts):
        raise ValueError("stacks must exactly match stack2repeated_count keys")
    for stack, count in counts.items():
        if not isinstance(stack, tuple) or not stack or not all(
            isinstance(name, str) for name in stack
        ):
            raise ValueError("each stack must be a nonempty tuple of function names")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ValueError("each repeated_count must be a positive integer")


def get_stacks_diff_by_func_name(a: StackInfo, b: StackInfo) -> float:
    """Return the mean relative count difference over the union of stacks.

    A missing stack has count zero. For each stack s, its contribution is
    abs(count_a-count_b)/(count_a+count_b). Thus identical stacks and counts
    contribute zero, shared stacks with different counts contribute between
    zero and one, and one-sided stacks contribute one. Two empty inputs have
    distance 0.0. Files and lines are ignored. The result is symmetric and lies
    in [0, 1]; it is one when nonempty inputs have no shared stack.
    """
    _validate_stack_info(a)
    _validate_stack_info(b)
    stacks_a, stacks_b = a["stacks"], b["stacks"]
    union = stacks_a | stacks_b
    if not union:
        return 0.0

    counts_a = a["stack2repeated_count"]
    counts_b = b["stack2repeated_count"]
    contributions = []
    for stack in sorted(union):
        count_a = counts_a.get(stack, 0)
        count_b = counts_b.get(stack, 0)
        contributions.append(abs(count_a - count_b) / (count_a + count_b))
    return math.fsum(contributions) / len(union)


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print(
            "usage: python get_stacks_diff_by_func_name.py REPORT_A REPORT_B",
            file=sys.stderr,
        )
        return 2
    try:
        a = convert_callwatch_results_to_set_of_func_names(args[0])
        b = convert_callwatch_results_to_set_of_func_names(args[1])
        score = get_stacks_diff_by_func_name(a, b)
    except (OSError, TypeError, ValueError) as exc:
        print(f"stack comparison: {exc}", file=sys.stderr)
        return 2
    print(score)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
