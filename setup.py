from setuptools import Extension, setup

setup(
    ext_modules=[
        Extension(
            "callwatch._callwatch",
            ["callwatch/_callwatch.c"],
            optional=True,
        )
    ]
)
