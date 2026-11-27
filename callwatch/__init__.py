"""Record the call stacks of functions defined under selected directories, or every call.

Usage::

    python -m callwatch --allowed-dirs=/repo/pkg script.py arg1 arg2
    python -m callwatch script.py            # every call, same as --all

The package is import-safe: it installs no hooks until :class:`callwatch.recorder.Recorder`
is started.
"""

__version__ = "0.1.0"
