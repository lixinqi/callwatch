"""Decide which code objects fall in the recorded scope.

``--allowed-dirs`` restricts recording to code defined under a set of absolute
directories.  Without it the default scope is user code: anything that
is not the standard library, an installed package under ``site-packages`` /
``dist-packages``, or callwatch itself.  ``--all`` disables the scope filter.

A decision is cached per code object; a code object's ``co_filename`` does not
change.  Symlinks are resolved on both sides.
"""

from __future__ import annotations

import os
import site
import sysconfig
from typing import Dict, Iterable, List

_MISSING = object()


def _is_below(path: str, directory: str) -> bool:
    if directory == os.sep:
        return True
    return path == directory or path.startswith(directory + os.sep)


class CodeMatcher:
    """Cache a boolean decision per source file name.

    Code objects compare structurally, so two different files can share a code
    object key; the file name is the only input these matchers use.
    """

    __slots__ = ("_cache",)

    def __init__(self) -> None:
        self._cache: Dict[str, bool] = {}

    def match(self, code) -> bool:
        filename = code.co_filename
        allowed = self._cache.get(filename, _MISSING)
        if allowed is _MISSING:
            allowed = self._allows(code)
            self._cache[filename] = allowed
        return allowed

    def _allows(self, code) -> bool:
        raise NotImplementedError

    @property
    def scope(self) -> str:
        raise NotImplementedError

    @property
    def allowed_dirs(self) -> List[str]:
        return []


class DirectoryMatcher(CodeMatcher):
    """Allow code defined at or below one of the given directories."""

    __slots__ = ("dirs",)

    def __init__(self, dirs: Iterable[str]) -> None:
        super().__init__()
        normalized: List[str] = []
        seen = set()
        for directory in dirs:
            path = os.path.normpath(os.path.realpath(directory))
            if path not in seen:
                seen.add(path)
                normalized.append(path)
        self.dirs = normalized

    def _allows(self, code) -> bool:
        filename = code.co_filename
        if not filename or filename.startswith("<"):
            return False
        path = os.path.realpath(filename)
        return any(_is_below(path, directory) for directory in self.dirs)

    @property
    def scope(self) -> str:
        return "allowed-dirs"

    @property
    def allowed_dirs(self) -> List[str]:
        return self.dirs


class UserCodeMatcher(CodeMatcher):
    """Allow code that is not stdlib, site-packages or callwatch itself."""

    __slots__ = ("excluded",)

    def __init__(self, tool_dir: str) -> None:
        super().__init__()
        excluded = {os.path.realpath(tool_dir)}
        paths = sysconfig.get_paths()
        for key in ("stdlib", "platstdlib", "purelib", "platlib"):
            value = paths.get(key)
            if value:
                excluded.add(os.path.realpath(value))
        try:
            for value in site.getsitepackages():
                excluded.add(os.path.realpath(value))
        except Exception:
            pass
        try:
            excluded.add(os.path.realpath(site.getusersitepackages()))
        except Exception:
            pass
        stdlib = os.path.dirname(os.path.abspath(os.__file__))
        excluded.add(os.path.realpath(stdlib))
        self.excluded = sorted(excluded)

    def _allows(self, code) -> bool:
        filename = code.co_filename
        if not filename or filename.startswith("<"):
            return False
        path = os.path.realpath(filename)
        return not any(_is_below(path, prefix) for prefix in self.excluded)

    @property
    def scope(self) -> str:
        return "user-code"
