"""Export a Callwatch host timeline to Chrome trace events."""

import argparse
import json
from pathlib import Path


def chrome_trace(report):
    if report.get("format") != "callwatch/timeline-1":
        raise ValueError("expected a Callwatch --watched report")
    spans = []
    for e in report["events"]:
        if "end_ns" not in e:
            continue
        spans.append(
            {
                "name": e["target"],
                "ph": "X",
                "cat": "python",
                "pid": report["pid"],
                "tid": e["thread_id"],
                "ts": (e["start_ns"] - report["origin_ns"]) / 1000,
                "dur": e["duration_ns"] / 1000,
                "args": {
                    k: v for k, v in e.items() if k not in ("target", "thread_id", "start_ns", "end_ns")
                },
            }
        )
    return {"traceEvents": sorted(spans, key=lambda s: s["ts"]), "displayTimeUnit": "ns"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error("use a separate output file")
    data = json.loads(args.source.read_text(encoding="utf-8"))
    args.output.write_text(json.dumps(chrome_trace(data), ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
