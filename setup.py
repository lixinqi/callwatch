import os
import sys
import sysconfig

from setuptools import Extension, setup

extensions = [
    Extension("callwatch._callwatch", ["callwatch/_callwatch.c"], optional=True)
]
if (
    os.name == "posix"
    and sys.version_info >= (3, 12)
    and sys.implementation.name == "cpython"
    and not sysconfig.get_config_var("Py_GIL_DISABLED")
):
    extensions.append(
        Extension(
            "callwatch._event_buffer", ["callwatch/_event_buffer.c"], optional=True
        )
    )

setup(ext_modules=extensions)
