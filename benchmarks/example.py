"""Collect one batch after warmup and verify the underlying result."""

import sys
from pathlib import Path

from inputs.work import count_errors, make_batch, summarize

from callwatch import watch
from callwatch.watched import WatchedTimeline

batch = make_batch()
expected = summarize(batch)
watch(summarize)
watch(count_errors)
with Path(sys.argv[1]).open("w", encoding="utf-8") as stream:
    with WatchedTimeline(
        sequence=True, watched=True, metadata=True, stream=stream
    ) as trace:
        result = summarize(batch)
    assert result == expected == 200
    trace.finish()
