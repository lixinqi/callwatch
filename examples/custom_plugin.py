"""Attach only the number of rows to each selected call."""

import json

from callwatch import watch
from callwatch.watched import Plugin, WatchedTimeline


class BatchSizePlugin(Plugin):
    feature = "batch_size"

    def on_call(self, frame, event):
        rows = frame.f_locals.get("rows")
        if type(rows) is list:
            event[self.feature] = len(rows)


@watch
def process(rows):
    return sum(rows)


if __name__ == "__main__":
    with WatchedTimeline(plugins=[BatchSizePlugin()]) as recording:
        result = process([1, 2, 3])
    report = recording.as_dict()
    assert result == 6
    assert report["events"][0]["batch_size"] == 3
    print(json.dumps(report))
