from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from textual.pilot import Pilot

QUIET_ROUNDS = 2


async def wait_until(
    pilot: Pilot[Any], condition: Callable[[], object], timeout: float = 10.0
) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"condition not met within {timeout}s")
        await pilot.pause()


async def settle(pilot: Pilot[Any], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    quiet = 0
    while quiet < QUIET_ROUNDS:
        if time.monotonic() > deadline:
            raise AssertionError(f"app still busy after {timeout}s: {list(pilot.app.workers)}")
        await pilot.pause()
        quiet = 0 if pilot.app.workers else quiet + 1
