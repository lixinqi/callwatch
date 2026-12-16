"""Check the business result and write only the post-warmup recording."""

import sys
from pathlib import Path

from callwatch import watch
from callwatch.watched import WatchedTimeline


@watch
def count_errors(lines):
    return sum(int(line.split()[-1]) >= 500 for line in lines)


@watch
def summarize(batch):
    return sum(count_errors(lines) for lines in batch)


def main(output_path):
    batch = [["GET / 200", "GET /items 503"], ["GET /items 500"]]
    expected = summarize(batch)
    with output_path.open("w", encoding="utf-8") as stream:
        with WatchedTimeline(
            flow=True, watched=True, metadata=True, stream=stream
        ) as recording:
            result = summarize(batch)
        assert result == expected == 2
        recording.finish()


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "batch.json"))
