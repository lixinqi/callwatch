"""Export a Callwatch host timeline to Chrome trace events."""

import argparse
import json
from pathlib import Path


def chrome_trace(report):
    if report.get("format") != "callwatch/events-1" or "duration" not in report.get(
        "features", ()
    ):
        raise ValueError("expected a Callwatch --duration report")
    trace_events = []
    for event in report["events"]:
        if "end_ns" not in event:
            continue
        trace_events.append(
            {
                "name": event["target"],
                "ph": "X",
                "cat": "python",
                "pid": report["pid"],
                "tid": event["thread_id"],
                "ts": (event["start_ns"] - report["origin_ns"]) / 1000,
                "dur": event["duration_ns"] / 1000,
                "args": {
                    key: value
                    for key, value in event.items()
                    if key not in ("target", "thread_id", "start_ns", "end_ns")
                },
            }
        )
    return {
        "traceEvents": sorted(trace_events, key=lambda entry: entry["ts"]),
        "displayTimeUnit": "ns",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve():
        parser.error("use a separate output file")
    data = json.loads(args.source.read_text(encoding="utf-8"))
    args.output.write_text(
        json.dumps(chrome_trace(data), ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
