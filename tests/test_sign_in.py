from __future__ import annotations

import json
from pathlib import Path

import pytest
from textual.widgets import ListView, Static

from kag import auth, cli, kaggle_sdk, new_command
from kag.config import Config
from kag.kaggle_api import Competition, KaggleFetchError
from kag.screens import competition_list, sign_in
from kag.screens.competition_list import CompetitionListScreen
from kag.screens.sign_in import MISSING, REJECTED, SignInScreen
from kag.tui import KagApp


def _competition() -> Competition:
    return Competition(
        slug="titanic",
        title="Titanic",
        deadline="2030-01-01",
        reward="Knowledge",
        team_count="10",
    )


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

    def fake_browser_sign_in(app: object, args: list[str]) -> int | None:
        state["calls"].append(args)
        if state["signs_in"]:
            credentials["signed_in"] = True
        return state["returncode"]

    monkeypatch.setattr(sign_in, "browser_sign_in", fake_browser_sign_in)
    return state


async def _choose(pilot: object, app: KagApp, option_id: str) -> None:
    options = app.screen.query_one("#sign-in-options", ListView)
    options.focus()
    options.index = [child.id for child in options.children].index(option_id)
    await pilot.press("enter")
    await pilot.pause(0.3)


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
        await pilot.pause(0.3)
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
        await pilot.pause(0.3)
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
        await pilot.pause(0.3)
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
        await pilot.pause(0.3)
        await _choose(pilot, app, "opt-browser")
        assert isinstance(app.screen, SignInScreen)
        assert "kag login" in _status(app)


@pytest.mark.asyncio
async def test_token_instructions_then_check_again(
    tmp_path: Path, credentials: dict, kaggle_lists: dict
) -> None:
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await pilot.pause(0.3)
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
        await pilot.pause(0.3)
        if how == "option":
            await _choose(pilot, app, "opt-quit")
        else:
            await pilot.press("escape")
            await pilot.pause(0.3)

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
        await pilot.pause(0.5)
        assert isinstance(app.screen, SignInScreen)
        assert app.screen.reason == REJECTED
        assert "Sign in to Kaggle again" in str(
            app.screen.query_one("#sign-in-title", Static).render()
        )

        kaggle_lists["error"] = None
        kaggle_sdk._api = object()
        await _choose(pilot, app, "opt-browser")
        assert kaggle_sdk._api is None
        await pilot.pause(0.3)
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
        await pilot.pause(0.5)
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
        await pilot.pause(0.5)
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
        await pilot.pause(0.3)
        assert isinstance(app.screen, CompetitionListScreen)

    assert browser["calls"] == [["--force"]]
    assert kaggle_lists["calls"] == 2


@pytest.mark.asyncio
async def test_missing_credentials_screen_has_no_source_note(
    tmp_path: Path, credentials: dict, kaggle_lists: dict
) -> None:
    app = KagApp(Config(kag_path=tmp_path))

    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        assert app.screen.query_one("#sign-in-source", Static).display is False
