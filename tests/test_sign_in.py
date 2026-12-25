from __future__ import annotations

import json
import os
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import SuspendNotSupported
from textual.pilot import Pilot
from textual.widgets import ListView, Static

from kag import auth, cli, kaggle_sdk, login, new_command
from kag.config import Config
from kag.kaggle_api import Competition, KaggleFetchError
from kag.screens import competition_list, sign_in
from kag.screens.competition_list import CompetitionListScreen
from kag.screens.sign_in import MISSING, REJECTED, SignInScreen
from kag.tui import KagApp
from tests.waiting import settle

real_remote_session_reason = login.remote_session_reason


def _competition() -> Competition:
    return Competition(
        slug="titanic",
        title="Titanic",
        deadline="2030-01-01",
        reward="Knowledge",
        team_count="10",
    )


@pytest.fixture(autouse=True)
def session(monkeypatch: pytest.MonkeyPatch) -> dict:
    state: dict = {"remote": None}
    monkeypatch.setattr(login, "remote_session_reason", lambda: state["remote"])
    return state


@pytest.fixture
def credentials(monkeypatch: pytest.MonkeyPatch) -> dict:
    state = {"signed_in": False, "details": "no credentials found; run `kag login`"}
    monkeypatch.setattr(auth, "kaggle_auth_status", lambda: (state["signed_in"], state["details"]))
    return state


@pytest.fixture
def kaggle_lists(monkeypatch: pytest.MonkeyPatch) -> dict:
    state: dict = {"error": None, "calls": 0}

    def entered() -> list[Competition]:
        state["calls"] += 1
        if state["error"]:
            raise KaggleFetchError(state["error"])
        return [_competition()]

    monkeypatch.setattr(competition_list, "list_entered_competitions", entered)
    monkeypatch.setattr(competition_list, "list_competitions_page", lambda **kwargs: ([], False))
    return state


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch, credentials: dict) -> dict:
    state: dict = {"calls": [], "returncode": 0, "signs_in": True}

    def fake_kaggle_sign_in(app: object, args: list[str]) -> int | None:
        state["calls"].append(args)
        if state["signs_in"]:
            credentials["signed_in"] = True
        return state["returncode"]

    monkeypatch.setattr(sign_in, "kaggle_sign_in", fake_kaggle_sign_in)
    return state


async def _choose(pilot: Pilot[Any], app: KagApp, option_id: str) -> None:
    options = app.screen.query_one("#sign-in-options", ListView)
    options.focus()
    options.index = [child.id for child in options.children].index(option_id)
    await pilot.press("enter")
    await settle(pilot)


def _status(app: KagApp) -> str:
    return str(app.screen.query_one("#sign-in-status", Static).render())


def test_auth_errors_are_recognised() -> None:
    assert auth.is_auth_error("Authentication required to call the Kaggle API.")
    assert auth.is_auth_error("401 Client Error: Unauthorized for url")
    assert not auth.is_auth_error("Kaggle competitions request timed out")
    assert not auth.is_auth_error(None)


@pytest.mark.asyncio
async def test_without_credentials_kag_asks_to_sign_in_before_the_picker(
    tmp_path: Path, credentials: dict, kaggle_lists: dict
) -> None:
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SignInScreen)
        assert app.screen.reason == MISSING
        assert not any(isinstance(s, CompetitionListScreen) for s in app.screen_stack)
        assert app.screen.query_one("#sign-in-token", Static).display is False

    assert kaggle_lists["calls"] == 0


@pytest.mark.asyncio
async def test_browser_sign_in_continues_to_the_picker_with_the_search(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, browser: dict
) -> None:
    app = KagApp(Config(kag_path=tmp_path), initial_query="tita")

    async with app.run_test() as pilot:
        await settle(pilot)
        await _choose(pilot, app, "opt-browser")
        assert isinstance(app.screen, CompetitionListScreen)
        assert app.screen.initial_query == "tita"

    assert browser["calls"] == [[]]
    assert kaggle_lists["calls"] == 1


@pytest.mark.asyncio
async def test_unfinished_browser_sign_in_stays_on_the_screen(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, browser: dict
) -> None:
    browser["signs_in"] = False
    browser["returncode"] = 1
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        await _choose(pilot, app, "opt-browser")
        assert isinstance(app.screen, SignInScreen)
        assert "Sign-in didn't finish" in _status(app)


@pytest.mark.asyncio
async def test_without_terminal_suspend_it_points_to_kag_login(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, browser: dict
) -> None:
    browser["returncode"] = None
    browser["signs_in"] = False
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        await _choose(pilot, app, "opt-browser")
        assert isinstance(app.screen, SignInScreen)
        assert "kag login" in _status(app)


@pytest.mark.asyncio
async def test_token_instructions_then_check_again(
    tmp_path: Path, credentials: dict, kaggle_lists: dict
) -> None:
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        await _choose(pilot, app, "opt-token")
        token = app.screen.query_one("#sign-in-token", Static)
        assert token.display is True
        assert "kaggle.com/settings/api" in str(token.render())

        await _choose(pilot, app, "opt-check")
        assert isinstance(app.screen, SignInScreen)
        assert "Still no Kaggle credentials found." in _status(app)

        credentials["signed_in"] = True
        await _choose(pilot, app, "opt-check")
        assert isinstance(app.screen, CompetitionListScreen)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["option", "escape"])
async def test_quitting_the_sign_in_screen_exits_kag(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, how: str
) -> None:
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        if how == "option":
            await _choose(pilot, app, "opt-quit")
        else:
            await pilot.press("escape")
            await settle(pilot)

    assert app.result is None
    assert app.return_code == 0
    assert kaggle_lists["calls"] == 0


@pytest.mark.asyncio
async def test_rejected_credentials_ask_to_sign_in_again_then_reload(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, browser: dict
) -> None:
    credentials["signed_in"] = True
    kaggle_lists["error"] = "401 Client Error: Unauthorized"
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SignInScreen)
        assert app.screen.reason == REJECTED
        assert "Sign in to Kaggle again" in str(
            app.screen.query_one("#sign-in-title", Static).render()
        )

        kaggle_lists["error"] = None
        kaggle_sdk._api = object()
        await _choose(pilot, app, "opt-browser")
        assert kaggle_sdk._api is None
        await settle(pilot)
        picker = app.screen
        assert isinstance(picker, CompetitionListScreen)
        assert picker._remote_error is None
        assert [c.slug for c in picker.joined_competitions] == ["titanic"]

    assert browser["calls"] == [["--force"]]
    assert kaggle_lists["calls"] == 2


@pytest.mark.asyncio
async def test_network_errors_keep_the_picker_and_name_the_connection(
    tmp_path: Path, credentials: dict, kaggle_lists: dict
) -> None:
    credentials["signed_in"] = True
    kaggle_lists["error"] = "Kaggle competitions request timed out"
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        assert isinstance(app.screen, CompetitionListScreen)
        message = app.screen._remote_error_text().plain
        assert "Kaggle said: Kaggle competitions request timed out" in message
        assert "check your internet connection" in message
        assert "auth" not in message


def test_kag_new_without_credentials_says_to_run_kag_login(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    credentials: dict,
) -> None:
    monkeypatch.setattr(new_command.Config, "load", classmethod(lambda cls: Config(tmp_path)))
    monkeypatch.setattr(cli, "check_kaggle_cli", lambda: None)

    code = new_command.run_new(["titanic", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert code == new_command.EXIT_ERROR
    assert result["status"] == "error"
    assert result["message"].startswith("Not signed in to Kaggle")
    assert "kag login" in result["message"]
    assert not (tmp_path / "titanic").exists()


@pytest.mark.asyncio
async def test_rejected_screen_names_a_credential_that_outranks_browser_sign_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    credentials: dict,
    kaggle_lists: dict,
    browser: dict,
) -> None:
    hint = "Kaggle uses ~/.kaggle/kaggle.json before browser sign-in. Delete it."
    blocker = {"value": hint}
    monkeypatch.setattr(auth, "browser_sign_in_blocker", lambda: blocker["value"])
    credentials["signed_in"] = True
    kaggle_lists["error"] = "401 Client Error: Unauthorized"
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SignInScreen)
        source = app.screen.query_one("#sign-in-source", Static)
        assert source.display is True
        assert str(source.render()) == hint

        await _choose(pilot, app, "opt-browser")
        assert isinstance(app.screen, SignInScreen)
        assert "Kaggle won't use it yet" in _status(app)
        assert kaggle_lists["calls"] == 1

        blocker["value"] = None
        kaggle_lists["error"] = None
        await _choose(pilot, app, "opt-check")
        await settle(pilot)
        assert isinstance(app.screen, CompetitionListScreen)

    assert browser["calls"] == [["--force"]]
    assert kaggle_lists["calls"] == 2


@pytest.mark.asyncio
async def test_missing_credentials_screen_has_no_source_note(
    tmp_path: Path, credentials: dict, kaggle_lists: dict
) -> None:
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        assert app.screen.query_one("#sign-in-source", Static).display is False


def _option_ids(app: KagApp) -> list[str | None]:
    return [child.id for child in app.screen.query_one("#sign-in-options", ListView).children]


@pytest.mark.asyncio
async def test_code_sign_in_is_always_offered_after_the_browser(
    tmp_path: Path, credentials: dict, kaggle_lists: dict
) -> None:
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        assert _option_ids(app)[:2] == ["opt-browser", "opt-code"]
        assert app.screen.query_one("#sign-in-options", ListView).index == 0
        assert app.screen.query_one("#sign-in-remote", Static).display is False


@pytest.mark.asyncio
async def test_remote_session_lists_the_code_option_first_and_says_why(
    tmp_path: Path, session: dict, credentials: dict, kaggle_lists: dict
) -> None:
    session["remote"] = "You're connected over SSH, so your browser can't reach kag here."
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        assert _option_ids(app)[:2] == ["opt-code", "opt-browser"]
        assert app.screen.query_one("#sign-in-options", ListView).index == 0
        remote = app.screen.query_one("#sign-in-remote", Static)
        assert remote.display is True
        assert str(remote.render()) == (
            "You're connected over SSH, so your browser can't reach kag here. "
            "Sign in with a code instead."
        )


@pytest.mark.asyncio
async def test_code_sign_in_runs_the_paste_code_flow_then_continues(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, browser: dict
) -> None:
    app = KagApp(Config(kag_path=tmp_path), initial_query="tita")

    async with app.run_test() as pilot:
        await settle(pilot)
        await _choose(pilot, app, "opt-code")
        assert isinstance(app.screen, CompetitionListScreen)
        assert app.screen.initial_query == "tita"

    assert browser["calls"] == [["--no-launch-browser"]]


@pytest.mark.asyncio
async def test_code_sign_in_after_rejected_credentials_forces_a_new_sign_in(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, browser: dict
) -> None:
    credentials["signed_in"] = True
    kaggle_lists["error"] = "401 Client Error: Unauthorized"
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        assert isinstance(app.screen, SignInScreen)
        kaggle_lists["error"] = None
        kaggle_sdk._api = object()
        await _choose(pilot, app, "opt-code")
        assert kaggle_sdk._api is None
        await settle(pilot)
        assert isinstance(app.screen, CompetitionListScreen)

    assert browser["calls"] == [["--force", "--no-launch-browser"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("option_id", ["opt-browser", "opt-code"])
async def test_cancelled_sign_in_stays_on_the_screen(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, browser: dict, option_id: str
) -> None:
    browser["returncode"] = login.LOGIN_CANCELLED
    browser["signs_in"] = False
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        await _choose(pilot, app, option_id)
        assert isinstance(app.screen, SignInScreen)
        status = _status(app)
        assert status.startswith("Sign-in cancelled.")
        if option_id == "opt-browser":
            assert "localhost refused to connect" in status
            assert "Sign in with a code (SSH or remote)" in status
        else:
            assert "localhost" not in status


@pytest.mark.asyncio
async def test_code_sign_in_without_terminal_suspend_points_to_kag_login_code(
    tmp_path: Path, credentials: dict, kaggle_lists: dict, browser: dict
) -> None:
    browser["returncode"] = None
    browser["signs_in"] = False
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await settle(pilot)
        await _choose(pilot, app, "opt-code")
        assert "`kag login --code`" in _status(app)


def _interrupting_run(calls: list[list[str]]) -> object:
    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(cmd)
        os.kill(os.getpid(), signal.SIGINT)
        return SimpleNamespace(returncode=0)

    return fake_run


@pytest.mark.asyncio
@pytest.mark.parametrize("option_id", ["opt-browser", "opt-code"])
async def test_ctrl_c_during_suspended_sign_in_returns_to_the_sign_in_screen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    credentials: dict,
    kaggle_lists: dict,
    option_id: str,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(login.subprocess, "run", _interrupting_run(calls))
    app = KagApp(Config(kag_path=tmp_path))

    @contextmanager
    def fake_suspend() -> Iterator[None]:
        yield

    monkeypatch.setattr(app, "suspend", fake_suspend)
    app_handler_calls: list[int] = []

    def app_handler(signum: int, frame: object) -> None:
        app_handler_calls.append(signum)

    previous = signal.signal(signal.SIGINT, app_handler)
    try:
        async with app.run_test() as pilot:
            await settle(pilot)
            await _choose(pilot, app, option_id)
            assert isinstance(app.screen, SignInScreen)
            assert _status(app).startswith("Sign-in cancelled.")
            assert app.is_running
            assert app_handler_calls == []
            assert signal.getsignal(signal.SIGINT) is app_handler
    finally:
        signal.signal(signal.SIGINT, previous)

    expected_flag = "--no-launch-browser" if option_id == "opt-code" else "login"
    assert len(calls) == 1
    assert calls[0][-1] == expected_flag


def test_run_kaggle_login_reports_ctrl_c_and_restores_the_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(login.subprocess, "run", _interrupting_run(calls))
    app_handler_calls: list[int] = []

    def app_handler(signum: int, frame: object) -> None:
        app_handler_calls.append(signum)

    previous = signal.signal(signal.SIGINT, app_handler)
    try:
        assert login.run_kaggle_login(["--no-launch-browser"]) == login.LOGIN_CANCELLED
        assert app_handler_calls == []
        assert signal.getsignal(signal.SIGINT) is app_handler
    finally:
        signal.signal(signal.SIGINT, previous)

    assert calls[0][-3:] == ["auth", "login", "--no-launch-browser"]


def test_run_kaggle_login_returns_the_exit_code_without_ctrl_c(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        login.subprocess, "run", lambda cmd, *args, **kwargs: SimpleNamespace(returncode=1)
    )
    handler = signal.getsignal(signal.SIGINT)

    assert login.run_kaggle_login([]) == 1
    assert signal.getsignal(signal.SIGINT) is handler


def test_run_kaggle_login_treats_child_sigint_exit_as_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        login.subprocess,
        "run",
        lambda cmd, *args, **kwargs: SimpleNamespace(returncode=-signal.SIGINT),
    )

    assert login.run_kaggle_login([]) == login.LOGIN_CANCELLED


def test_run_kaggle_login_off_the_main_thread_leaves_signals_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        login.subprocess, "run", lambda cmd, *args, **kwargs: SimpleNamespace(returncode=0)
    )
    results: list[int] = []
    worker = threading.Thread(target=lambda: results.append(login.run_kaggle_login([])))
    worker.start()
    worker.join()

    assert results == [0]


class _SuspendingApp:
    def __init__(self, supported: bool = True):
        self.supported = supported
        self.suspended = False

    @contextmanager
    def suspend(self) -> Iterator[None]:
        if not self.supported:
            raise SuspendNotSupported()
        self.suspended = True
        yield
        self.suspended = False


@pytest.mark.parametrize(
    ("args", "expected", "unexpected"),
    [
        ([], ['"localhost refused to connect"', "Ctrl+C", "Sign in with a code"], "paste"),
        (["--no-launch-browser"], ["paste the code", "Ctrl+C"], "localhost"),
    ],
)
def test_kaggle_sign_in_explains_the_flow_in_the_suspended_terminal(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    expected: list[str],
    unexpected: str,
) -> None:
    app = _SuspendingApp()
    seen: list[tuple[list[str], bool]] = []

    def fake_login(login_args: list[str]) -> int:
        seen.append((list(login_args), app.suspended))
        return 0

    monkeypatch.setattr(login, "run_kaggle_login", fake_login)

    assert sign_in.kaggle_sign_in(app, args) == 0

    out = capsys.readouterr().out
    assert seen == [(args, True)]
    for text in expected:
        assert text in out
    assert unexpected not in out


def test_kaggle_sign_in_without_suspend_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_if_called(args: list[str]) -> int:
        raise AssertionError("sign-in should not run")

    monkeypatch.setattr(login, "run_kaggle_login", fail_if_called)

    assert sign_in.kaggle_sign_in(_SuspendingApp(supported=False), []) is None


@pytest.mark.parametrize(
    ("platform", "env", "remote"),
    [
        ("linux", {"DISPLAY": ":0", "SSH_CONNECTION": "10.0.0.2 5000 10.0.0.1 22"}, "SSH"),
        ("darwin", {"SSH_TTY": "/dev/pts/3"}, "SSH"),
        ("linux", {}, "no display"),
        ("linux", {"DISPLAY": ":0"}, None),
        ("linux", {"WAYLAND_DISPLAY": "wayland-1"}, None),
        ("linux", {"DISPLAY": "", "WAYLAND_DISPLAY": ""}, "no display"),
        ("darwin", {}, None),
    ],
)
def test_remote_session_reason(
    monkeypatch: pytest.MonkeyPatch, platform: str, env: dict[str, str], remote: str | None
) -> None:
    for name in ("SSH_CONNECTION", "SSH_TTY", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(login.sys, "platform", platform)

    reason = real_remote_session_reason()

    if remote is None:
        assert reason is None
    else:
        assert reason is not None and remote in reason
