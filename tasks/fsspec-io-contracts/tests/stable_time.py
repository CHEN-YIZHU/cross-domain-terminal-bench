"""Drive the upstream cache-expiration test without scheduler delays."""

import time

import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    if item.nodeid != "fsspec/implementations/tests/test_cached.py::test_expiry":
        yield
        return

    wall_origin = time.time()
    monotonic_origin = time.monotonic()
    elapsed = 0.0

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    with pytest.MonkeyPatch.context() as clock:
        clock.setattr(time, "time", lambda: wall_origin + elapsed)
        clock.setattr(time, "monotonic", lambda: monotonic_origin + elapsed)
        clock.setattr(time, "sleep", advance)
        yield
