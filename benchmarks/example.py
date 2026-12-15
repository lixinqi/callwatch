"""Warm up a small CPU transformer, then trace one forward pass."""

import sys
from pathlib import Path

import torch
from inputs.model import Network

from callwatch.matcher import DirectoryMatcher
from callwatch.watched import WatchedTimeline

torch.manual_seed(42)
torch.set_num_threads(1)
model = Network().eval()
x = torch.randn(1, 128, 256)
scope = DirectoryMatcher([str(Path(__file__).resolve().parent / "inputs")])
with torch.no_grad():
    expected = model(x)
    with WatchedTimeline(
        scope, sequence=True, watched=True, pytorch=True, operators=True
    ) as warmup:
        model(x)
    with Path(sys.argv[1]).open("w", encoding="utf-8") as stream:
        with WatchedTimeline(
            scope,
            metadata=True,
            sequence=True,
            watched=True,
            pytorch=True,
            operators=True,
            stream=stream,
        ) as trace:
            actual = model(x)
        assert torch.equal(actual, expected)
        trace.finish()
