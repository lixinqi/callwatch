"""Compute the normalized symmetric difference between two stack sets."""

from __future__ import annotations

import sys
from typing import Set, Tuple

Stack = Tuple[str, ...]
StackSet = Set[Stack]


def get_stacks_diff_by_func_name(a: StackSet, b: StackSet) -> float:
    """Return the Jaccard distance between two function-name stack sets.

    The result is ``|a △ b| / |a ∪ b|`` in [0, 1].  Two empty sets have
    distance 0.0.
    """
    union = a | b
    if not union:
        return 0.0
    return len(a ^ b) / len(union)


def main(argv: list[str] | None = None) -> int:
    from convert_callwatch_results_to_set_of_func_names import (
        convert_callwatch_results_to_set_of_func_names as convert,
    )

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print(
            "usage: python get_stacks_diff_by_func_name.py REPORT_A REPORT_B",
            file=sys.stderr,
        )
        return 2
    a = convert(args[0])
    b = convert(args[1])
    print(get_stacks_diff_by_func_name(a, b))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
