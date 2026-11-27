"""Match code objects by the directory of the source file that defines them.

``--allowed-dirs`` takes a set of absolute directories.  A call matches when
the called code object's ``co_filename`` resolves to a path at or below one of
those directories.  Directory boundaries are respected: ``/a/b`` matches
``/a/b/mod.py`` but not ``/a/bc/mod.py``.  Symlinks are resolved on both sides.
"""

from __future__ import annotations

import os
from typing import Dict, Iterable, List

_MISSING = object()


class DirectoryMatcher:
    """Decide whether a code object is defined under an allowed directory."""

    __slots__ = ("dirs", "_cache")

    def __init__(self, dirs: Iterable[str]) -> None:
        normalized: List[str] = []
        seen = set()
        for directory in dirs:
            path = os.path.normpath(os.path.realpath(directory))
            if path not in seen:
                seen.add(path)
                normalized.append(path)
        self.dirs = normalized
        self._cache: Dict[object, bool] = {}

    def match(self, code) -> bool:
        """Return True when ``code`` was defined under one of the directories."""
        allowed = self._cache.get(code, _MISSING)
        if allowed is _MISSING:
            allowed = self._is_under_allowed_dir(code.co_filename)
            self._cache[code] = allowed
        return allowed

    def _is_under_allowed_dir(self, filename: str) -> bool:
        if not filename or filename.startswith("<"):
            return False
        path = os.path.realpath(filename)
        for directory in self.dirs:
            if directory == os.sep or path == directory:
                return True
            if path.startswith(directory + os.sep):
                return True
        return False
