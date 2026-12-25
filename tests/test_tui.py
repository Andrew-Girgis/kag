from __future__ import annotations

from pathlib import Path

import pytest

from kag.config import Config
from kag.kaggle_api import Competition, CompetitionFile, FileListResult
from kag.screens.access_required import AccessRequiredScreen
from kag.screens.confirm_download import ConfirmDownloadScreen
from kag.screens.creating_project import CreatingProjectScreen
from kag.screens.competition_list import CompetitionListScreen
from kag.screens.editor_select import EditorSelectScreen
from kag import screens
from kag.tui import KagApp
from kag.update_check import UpdateNotice


def test_project_creation_failure_does_not_set_result(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="forbidden-download",
        title="Forbidden Download",
        deadline="",
        reward="",
        team_count="0",
    )
    app = KagApp(Config(kag_path=tmp_path))
    notifications: list[str] = []
    pushed_screens: list[object] = []

    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notifications.append(message))
    monkeypatch.setattr(
        app, "push_screen", lambda screen, callback=None: pushed_screens.append(screen)
    )
    monkeypatch.setattr(app, "exit", lambda *args, **kwargs: None)

    app._on_project_created(
        CreatingProjectScreen.Finished(competition, error="403 Client Error: Forbidden")
    )

    assert app.result is None
    assert notifications == ["403 Client Error: Forbidden"]
    assert isinstance(pushed_screens[0], ConfirmDownloadScreen)


def test_editor_selected_pushes_project_creation_screen(tmp_path) -> None:
    competition = Competition(
        slug="has-access",
        title="Has Access",
        deadline="",
        reward="",
        team_count="0",
    )
    app = KagApp(Config(kag_path=tmp_path, auto_venv=False))
    pushed_screens: list[object] = []
    app.push_screen = lambda screen, callback=None: pushed_screens.append(screen)  # type: ignore[method-assign]

    app._on_editor_selected(
        EditorSelectScreen.Selected(competition=competition, download_files=True, editor="code")
    )

    screen = pushed_screens[0]
    assert isinstance(screen, CreatingProjectScreen)
    assert screen.download_files is True
    assert screen.editor == "code"


def test_project_creation_cancel_returns_quietly(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    competition = Competition(
        slug="cancelled",
        title="Cancelled",
        deadline="",
        reward="",
        team_count="0",
    )
    app = KagApp(Config(kag_path=tmp_path))
    notifications: list[str] = []
    pushed_screens: list[object] = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notifications.append(message))
    monkeypatch.setattr(
        app, "push_screen", lambda screen, callback=None: pushed_screens.append(screen)
    )

    app._on_project_created(CreatingProjectScreen.Finished(competition, cancelled=True))

    assert app.result is None
    assert notifications == ["Project setup cancelled."]
    assert pushed_screens == []


def test_download_confirmation_denied_access_pushes_access_required_screen(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="needs-rules",
        title="Needs Rules",
        deadline="",
        reward="",
        team_count="0",
    )
    app = KagApp(Config(kag_path=tmp_path))
    pushed_screens: list[object] = []

    monkeypatch.setattr(
        app, "push_screen", lambda screen, callback=None: pushed_screens.append(screen)
    )

    app._on_download_confirmed(
        ConfirmDownloadScreen.Confirmed(
            competition=competition,
            download_files=True,
            access_ok=False,
            access_details="403 Forbidden",
        )
    )

    assert isinstance(pushed_screens[0], AccessRequiredScreen)
    assert pushed_screens[0].details == "403 Forbidden"
    assert app.result is None


def test_competition_selection_not_joined_pushes_access_required_before_download_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="needs-rules",
        title="Needs Rules",
        deadline="",
        reward="",
        team_count="0",
    )
    app = KagApp(Config(kag_path=tmp_path))
    pushed_screens: list[object] = []

    monkeypatch.setattr(
        app, "push_screen", lambda screen, callback=None: pushed_screens.append(screen)
    )

    app._on_competition_selected(CompetitionListScreen.Selected(competition=competition))

    assert isinstance(pushed_screens[0], AccessRequiredScreen)
    assert app.result is None


def test_competition_selection_access_success_pushes_download_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="has-access",
        title="Has Access",
        deadline="",
        reward="",
        team_count="0",
        is_joined=True,
    )
    app = KagApp(Config(kag_path=tmp_path))
    pushed_screens: list[object] = []

    monkeypatch.setattr(
        app, "push_screen", lambda screen, callback=None: pushed_screens.append(screen)
    )

    app._on_competition_selected(CompetitionListScreen.Selected(competition=competition))

    assert isinstance(pushed_screens[0], ConfirmDownloadScreen)


def test_download_confirmation_access_success_pushes_editor_screen(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="has-access",
        title="Has Access",
        deadline="",
        reward="",
        team_count="0",
    )
    app = KagApp(Config(kag_path=tmp_path))
    pushed_screens: list[object] = []

    monkeypatch.setattr(
        app, "push_screen", lambda screen, callback=None: pushed_screens.append(screen)
    )

    app._on_download_confirmed(
        ConfirmDownloadScreen.Confirmed(competition=competition, download_files=True)
    )

    assert isinstance(pushed_screens[0], EditorSelectScreen)


def test_confirmed_file_listing_is_passed_to_project_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    joined = Competition("titanic", "Titanic", "", "", "0", is_joined=True)
    listing = FileListResult(True, (CompetitionFile("train.csv", 10),))
    app = KagApp(Config(kag_path=tmp_path))
    pushed: list[object] = []
    monkeypatch.setattr(app, "push_screen", lambda screen, callback=None: pushed.append(screen))

    app._on_download_confirmed(
        ConfirmDownloadScreen.Confirmed(joined, download_files=True, file_listing=listing)
    )
    app._create_project(joined, True, None, None)
    assert isinstance(pushed[-1], CreatingProjectScreen)
    assert pushed[-1].file_listing is listing

    app._start_project_flow(joined)
    app._create_project(joined, False, None, None)
    assert isinstance(pushed[-1], CreatingProjectScreen)
    assert pushed[-1].file_listing is None


def test_access_required_join_opens_kaggle_and_retries_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="needs-rules",
        title="Needs Rules",
        deadline="",
        reward="",
        team_count="0",
    )
    screen = AccessRequiredScreen(competition, "403 Forbidden")
    opened_pages: list[tuple[str, str]] = []
    dismissed: list[AccessRequiredScreen.Resolved | None] = []

    monkeypatch.setattr(
        screens.access_required,
        "open_competition_page",
        lambda slug, page: opened_pages.append((slug, page)),
    )
    monkeypatch.setattr(
        screen, "_check_access", lambda: screen._on_access_checked(True, "Access confirmed")
    )
    monkeypatch.setattr(screen, "dismiss", lambda result=None: dismissed.append(result))

    screen.on_list_view_selected(
        type("Event", (), {"item": type("Item", (), {"id": "opt-join"})()})()
    )

    assert opened_pages == [("needs-rules", "overview"), ("needs-rules", "rules")]
    assert dismissed
    assert dismissed[0] is not None
    assert dismissed[0].download_files is True
    assert competition.is_joined is True


def test_access_required_already_joined_retries_without_opening_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="needs-rules",
        title="Needs Rules",
        deadline="",
        reward="",
        team_count="0",
    )
    screen = AccessRequiredScreen(competition, "403 Forbidden")
    opened_pages: list[tuple[str, str]] = []
    dismissed: list[AccessRequiredScreen.Resolved | None] = []

    monkeypatch.setattr(
        screens.access_required,
        "open_competition_page",
        lambda slug, page: opened_pages.append((slug, page)),
    )
    monkeypatch.setattr(
        screen, "_check_access", lambda: screen._on_access_checked(True, "Access confirmed")
    )
    monkeypatch.setattr(screen, "dismiss", lambda result=None: dismissed.append(result))

    screen.on_list_view_selected(
        type("Event", (), {"item": type("Item", (), {"id": "opt-already-joined"})()})()
    )

    assert opened_pages == []
    assert dismissed
    assert dismissed[0] is not None
    assert dismissed[0].download_files is True
    assert competition.is_joined is True


def test_access_required_retry_success_dismisses_to_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="needs-rules",
        title="Needs Rules",
        deadline="",
        reward="",
        team_count="0",
    )
    screen = AccessRequiredScreen(competition, "403 Forbidden")
    dismissed: list[AccessRequiredScreen.Resolved | None] = []

    monkeypatch.setattr(screen, "dismiss", lambda result=None: dismissed.append(result))

    screen._on_access_checked(True, "Access confirmed")

    assert dismissed
    assert dismissed[0] is not None
    assert dismissed[0].download_files is True


def test_access_required_retry_failure_preserves_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    competition = Competition(
        slug="needs-rules",
        title="Needs Rules",
        deadline="",
        reward="",
        team_count="0",
    )
    screen = AccessRequiredScreen(competition, "403 Forbidden")
    dismissed: list[object] = []

    monkeypatch.setattr(screen, "dismiss", lambda result=None: dismissed.append(result))
    monkeypatch.setattr(
        screen, "query_one", lambda *args, **kwargs: (_ for _ in ()).throw(Exception())
    )

    screen._on_access_checked(False, "still forbidden")

    assert dismissed == []
    assert screen.details == "still forbidden"


def test_access_required_skip_download_dismisses_without_download() -> None:
    competition = Competition(
        slug="needs-rules",
        title="Needs Rules",
        deadline="",
        reward="",
        team_count="0",
    )
    screen = AccessRequiredScreen(competition, "403 Forbidden")
    dismissed: list[AccessRequiredScreen.Resolved | None] = []

    screen.dismiss = lambda result=None: dismissed.append(result)  # type: ignore[method-assign]

    screen.on_list_view_selected(
        type("Event", (), {"item": type("Item", (), {"id": "opt-skip"})()})()
    )

    assert dismissed
    assert dismissed[0] is not None
    assert dismissed[0].download_files is False
    assert competition.is_joined is False


def test_update_notice_notifies_user(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = KagApp(Config(kag_path=tmp_path))
    notifications: list[str] = []
    notice = UpdateNotice(
        current_version="0.1.0",
        latest_version="0.1.1",
        upgrade_hint="Run: uv tool upgrade kag",
    )

    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notifications.append(message))

    app._show_update_notice(notice)

    assert notifications == ["kag 0.1.1 is available. You have 0.1.0. Run: uv tool upgrade kag"]


def test_missing_update_notice_does_not_notify(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = KagApp(Config(kag_path=tmp_path))
    notifications: list[str] = []

    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notifications.append(message))

    app._show_update_notice(None)

    assert notifications == []


def test_project_warnings_are_shown_after_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    competition = Competition(
        slug="titanic", title="Titanic", deadline="", reward="", team_count="0"
    )
    app = KagApp(Config(kag_path=tmp_path))
    monkeypatch.setattr(app, "exit", lambda *args, **kwargs: None)

    app._on_project_created(
        CreatingProjectScreen.Finished(
            competition,
            project_path=str(tmp_path / "titanic"),
            warnings=["Couldn't set up git (git isn't installed)."],
        )
    )

    assert app.result == str(tmp_path / "titanic")
    assert app.messages == ["Couldn't set up git (git isn't installed)."]


def test_invalid_competition_slug_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    competition = Competition(slug="../evil", title="Evil", deadline="", reward="", team_count="0")
    app = KagApp(Config(kag_path=tmp_path))
    notifications: list[str] = []
    pushed: list[object] = []
    monkeypatch.setattr(app, "notify", lambda message, **kwargs: notifications.append(message))
    monkeypatch.setattr(app, "push_screen", lambda screen, callback=None: pushed.append(screen))

    app._on_competition_selected(CompetitionListScreen.Selected(competition=competition))

    assert pushed == []
    assert len(notifications) == 1 and "'../evil'" in notifications[0]
