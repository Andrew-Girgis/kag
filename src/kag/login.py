from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager

from .kaggle_api import kaggle_command

CODE_FLOW_FLAG = "--no-launch-browser"
LOGIN_CANCELLED = 130


def remote_session_reason() -> str | None:
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return "You're connected over SSH, so your browser can't reach kag here."
    if sys.platform.startswith("linux") and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return "This machine has no display, so open the sign-in link on another device."
    return None


@contextmanager
def catch_interrupt() -> Generator[threading.Event, None, None]:
    interrupted = threading.Event()
    if threading.current_thread() is not threading.main_thread():
        yield interrupted
        return
    previous = signal.signal(signal.SIGINT, lambda signum, frame: interrupted.set())
    try:
        yield interrupted
    finally:
        signal.signal(
            signal.SIGINT, previous if previous is not None else signal.default_int_handler
        )


def run_kaggle_login(args: Sequence[str]) -> int:
    with catch_interrupt() as interrupted:
        returncode = subprocess.run(kaggle_command("auth", "login", *args)).returncode
    if interrupted.is_set() or returncode == -signal.SIGINT:
        return LOGIN_CANCELLED
    return returncode
