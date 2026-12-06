from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from kag import auth, kaggle_api, kaggle_sdk

_REAL_POPEN = subprocess.Popen


IMPORTS_KAGGLE = re.compile(r"\b(?:from|import)\s+kaggle\b")


def _is_kaggle_command(cmd: Sequence[str] | str) -> bool:
    if isinstance(cmd, str):
        return cmd.startswith("kaggle ") or " -m kaggle" in cmd or bool(IMPORTS_KAGGLE.search(cmd))
    parts = [str(part) for part in cmd]
    if not parts:
        return False
    if Path(parts[0]).stem == "kaggle":
        return True
    for flag, value in zip(parts[1:5], parts[2:6]):
        if flag == "-m" and value.split(".")[0] == "kaggle":
            return True
        if flag == "-c" and IMPORTS_KAGGLE.search(value):
            return True
    return False


@pytest.fixture(autouse=True)
def block_real_kaggle_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    real_run = subprocess.run
    real_popen = subprocess.Popen

    def guarded_run(cmd: Sequence[str] | str, *args: object, **kwargs: object) -> object:
        if _is_kaggle_command(cmd):
            raise AssertionError("tests must not call the real kaggle CLI")
        return real_run(cmd, *args, **kwargs)

    def guarded_popen(cmd: Sequence[str] | str, *args: object, **kwargs: object) -> object:
        if _is_kaggle_command(cmd):
            raise AssertionError("tests must not call the real kaggle CLI")
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(subprocess, "Popen", guarded_popen)


@pytest.fixture(autouse=True)
def block_real_kaggle_sdk(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def blocked_load_api() -> object:
        raise kaggle_sdk.KaggleSdkError("tests must not call the real Kaggle API")

    kaggle_sdk.reset()
    monkeypatch.setattr(kaggle_sdk, "_load_api", blocked_load_api)
    yield
    kaggle_sdk.reset()


@pytest.fixture(autouse=True)
def block_real_http(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked_request(*args: object, **kwargs: object) -> object:
        raise AssertionError("tests must not make real HTTP requests")

    monkeypatch.setattr(requests.sessions.Session, "request", blocked_request)


@pytest.fixture(autouse=True)
def signed_in_to_kaggle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth, "kaggle_auth_status", lambda: (True, "test credentials"))
    monkeypatch.setattr(auth, "browser_sign_in_blocker", lambda: None)


@pytest.fixture
def completed_process() -> type[SimpleNamespace]:
    return SimpleNamespace


FAKE_KAGGLE_INIT = """\
import os
import sys

IMPORT_ARGV0 = sys.argv[0]
if os.path.splitext(os.path.basename(IMPORT_ARGV0.replace("\\\\", "/")))[0] != "kaggle":
    print("Authentication required to call the Kaggle API.")
    try:
        exit(1)
    except SystemExit:
        pass
"""

FAKE_KAGGLE_CLI = """\
import sys

import kaggle


def main() -> None:
    print("fake kaggle")
    print(f"argv0 during import: {kaggle.IMPORT_ARGV0}")
    print(f"args: {sys.argv[1:]}")
    try:
        code = input()
    except ValueError as error:
        print(error)
        exit(1)
    print(f"code: {code}")
    if code == "bad":
        exit(1)
"""

FAKE_KAGGLE_MAIN = """\
from kaggle.cli import main

if __name__ == "__main__":
    main()
"""


@pytest.fixture
def run_bundled_cli_with_fake_kaggle(
    tmp_path: Path,
) -> Callable[..., subprocess.CompletedProcess[str]]:
    package = tmp_path / "fake-site" / "kaggle"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(FAKE_KAGGLE_INIT)
    (package / "cli.py").write_text(FAKE_KAGGLE_CLI)
    (package / "__main__.py").write_text(FAKE_KAGGLE_MAIN)
    home = tmp_path / "home"
    home.mkdir()
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("KAGGLE_") and key != "XDG_CONFIG_HOME"
    }
    env["PYTHONPATH"] = str(package.parent)
    env["HOME"] = str(home)

    def run(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        command = kaggle_api.kaggle_command(*args)
        with _REAL_POPEN(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            cwd=tmp_path,
        ) as process:
            stdout, stderr = process.communicate(stdin, timeout=30)
        completed = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        assert completed.stdout.startswith(("fake kaggle", "Authentication required")), (
            completed.stdout + completed.stderr
        )
        return completed

    return run
