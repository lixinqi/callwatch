"""Record the call stacks of user code, selected directories, or every call.

Usage::

    python -m callwatch script.py                    # user code
    python -m callwatch --allowed-dirs=/repo/pkg script.py
    python -m callwatch --all script.py              # every call

The package is import-safe: it installs no hooks until :class:`callwatch.recorder.Recorder`
is started.
"""

__version__ = "0.1.0"


def watch(fn):
    """Mark a Python function for optional event fields, without wrapping it."""
    from .events import watch as register

    return register(fn)


def unwatch(function):
    """Remove a global marker for future recordings."""
    from .events import unwatch as unregister

    return unregister(function)


def clear_watched():
    """Clear global markers for future recordings."""
    from .events import clear_watched as clear

    clear()
