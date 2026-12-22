"""Check the business result and write only the post-warmup recording."""

import sys
from pathlib import Path

from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder


def count_errors(lines):
    return sum(int(line.split()[-1]) >= 500 for line in lines)


def summarize(batch):
    return sum(count_errors(lines) for lines in batch)


def main(output_path):
    batch = [["GET / 200", "GET /items 503"], ["GET /items 500"]]
    expected = summarize(batch)
    with output_path.open("w", encoding="utf-8") as stream:
        matcher = DirectoryMatcher([str(Path(__file__).resolve().parent)])
        recording = Recorder(matcher, fmt="json", stream=stream)
        recording.start()
        try:
            result = summarize(batch)
        finally:
            recording.stop()
        assert result == expected == 2
        recording.finish()


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "batch.json"))
