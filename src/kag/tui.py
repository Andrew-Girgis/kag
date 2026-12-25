from collections.abc import Iterable
from functools import partial

from textual import work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.command import CommandPalette, DiscoveryHit, Hit, Hits, Provider
from textual.screen import Screen
from textual.widgets import Header, Footer

from . import __version__, auth, kaggle_sdk
from .config import THEME_ENV, Config, save_theme
from .kaggle_api import Competition, FileListResult, is_valid_slug
from .screens.access_required import AccessRequiredScreen
from .screens.competition_list import CompetitionListScreen
from .screens.editor_select import EditorSelectScreen
from .screens.existing_project import ExistingProjectScreen
from .screens.confirm_download import ConfirmDownloadScreen
from .screens.creating_project import CreatingProjectScreen
from .screens.install_packages import InstallPackagesScreen
from .screens.sign_in import MISSING, REJECTED, SignInScreen
from .environment import follow_up, needs_prompt
from .project import existing_project_dir
from .theme import ALIASES, resolve_theme, theme_label, theme_names
from .update_check import UpdateNotice, check_for_update


class ThemeProvider(Provider):
    @property
    def commands(self) -> list[tuple[str, str]]:
        return [
            ("terminal (your terminal's colours)" if name == "terminal" else name, name)
            for name in theme_names()
        ]

    async def discover(self) -> Hits:
        for label, name in self.commands:
            yield DiscoveryHit(label, partial(self.app.choose_theme, name))

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for label, name in self.commands:
            score = matcher.match(label)
            if score > 0:
                yield Hit(score, matcher.highlight(label), partial(self.app.choose_theme, name))


class KagApp(App):
    TITLE = "kag"
    SUB_TITLE = "Kaggle Competition Bootstrapper"
    CSS = """
    Screen {
        align: center middle;
    }
    #title {
        text-align: center;
        padding: 1;
        text-style: bold;
        color: #22beff;
        text-wrap: nowrap;
    }
    #legend {
        text-align: center;
        color: $text-muted;
        padding: 0 1 1 1;
    }
    .section-header {
        color: $text-muted;
        text-style: italic;
        padding: 1 0 0 2;
    }
    #comp-title {
        text-style: bold;
        padding: 1 0 0 2;
    }
    #download-question {
        padding: 1 0;
    }
    #buttons {
        padding: 1;
    }
    #confirm-dialog {
        padding: 1 2;
    }
    #existing-dialog, #creating-dialog {
        padding: 1 2;
    }
    #creating-title {
        text-style: bold;
    }
    #creating-spinner {
        height: 3;
    }
    #creating-elapsed, #creating-hint {
        color: $text-muted;
    }
    #install-dialog {
        padding: 1 2;
    }
    #install-title {
        text-style: bold;
    }
    #install-packages, #install-command {
        padding: 1 0 0 0;
    }
    #install-hint {
        color: $text-muted;
        padding: 1 0;
    }
    #existing-title {
        text-style: bold;
    }
    #existing-path {
        color: $text-muted;
    }
    #existing-summary, #existing-guidance {
        padding: 1 0 0 0;
    }
    #existing-options {
        margin: 1 0 0 0;
    }
    #sign-in-dialog {
        padding: 1 2;
    }
    #sign-in-title {
        text-style: bold;
    }
    #sign-in-guidance, #sign-in-details, #sign-in-remote, #sign-in-source, #sign-in-token,
    #sign-in-status {
        padding: 1 0 0 0;
    }
    #sign-in-details {
        color: $text-muted;
    }
    #sign-in-status, #sign-in-source {
        color: $warning;
    }
    #sign-in-options {
        margin: 1 0 0 0;
    }
    #editor-title {
        text-style: bold;
        padding: 1 0;
    }
    #helpbar {
        dock: bottom;
        width: 100%;
        padding: 0 1;
        color: $text-muted;
        background: $panel;
        border-top: solid $surface-lighten-2;
        text-style: bold;
    }
    App:ansi #helpbar {
        color: ansi_default;
        background: ansi_default;
        border-top: none;
        text-style: dim;
    }
    App:ansi ListView > ListItem.-highlight,
    App:ansi ListView:focus > ListItem.-highlight,
    App:ansi OptionList > .option-list--option-highlighted,
    App:ansi OptionList:focus > .option-list--option-highlighted {
        color: $block-cursor-foreground;
        background: $block-cursor-background;
        text-style: $block-cursor-text-style;
    }
    App:ansi CommandPalette {
        background: ansi_default;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit", show=True),
        Binding("ctrl+c", "quit", "Quit", show=False),
    ]

    def __init__(self, config: Config, initial_query: str = "", **kwargs):
        super().__init__(**kwargs)
        self.config = config
        self.initial_query = initial_query
        self.result: str | None = None
        self.messages: list[str] = []
        self._signing_in = False
        self._file_listing: FileListResult | None = None
        self.theme, self._theme_warning = resolve_theme(config.theme)
        self._startup_warnings = [*config.warnings]
        if self._theme_warning:
            self._startup_warnings.append(self._theme_warning)
        self.messages.extend(self._startup_warnings)

    def compose(self) -> ComposeResult:
        yield Header()
        yield Footer()

    def on_mount(self) -> None:
        signed_in, details = auth.kaggle_auth_status()
        if signed_in:
            self._open_picker()
        else:
            self._signing_in = True
            self.push_screen(SignInScreen(MISSING, details), self._on_signed_in)
        self._check_for_update()
        for warning in self._startup_warnings:
            self.notify(warning, severity="warning", timeout=10)

    def _open_picker(self) -> None:
        self.push_screen(CompetitionListScreen(self.config, initial_query=self.initial_query))

    def require_sign_in(self, details: str) -> None:
        if self._signing_in:
            return
        self._signing_in = True
        self.push_screen(SignInScreen(REJECTED, details), self._on_signed_in)

    def _on_signed_in(self, result: SignInScreen.Finished | None) -> None:
        self._signing_in = False
        if result is None or not result.signed_in:
            self.exit()
            return
        kaggle_sdk.reset()
        picker = next(
            (screen for screen in self.screen_stack if isinstance(screen, CompetitionListScreen)),
            None,
        )
        if picker is None:
            self._open_picker()
        else:
            picker.reload_remote()

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        yield SystemCommand(
            "Theme", "Change kag's colours (saved for next time)", self.search_themes
        )
        for command in super().get_system_commands(screen):
            if command.title != "Theme":
                yield command

    def search_themes(self) -> None:
        self.push_screen(
            CommandPalette(providers=[ThemeProvider], placeholder="Search for themes…")
        )

    def choose_theme(self, name: str) -> None:
        self.theme = ALIASES.get(name, name)
        label = theme_label(self.theme)
        try:
            path = save_theme(label)
        except Exception as exc:
            self.notify(f"Theme changed, but couldn't save it: {exc}", severity="error")
            return
        message = f"Theme set to {label} and saved to {path}."
        if self.config.theme_source == THEME_ENV:
            message += f" {THEME_ENV} is set, so it overrides this next time."
        self.config.theme = label
        self.notify(message, timeout=6)

    @work(thread=True)
    def _check_for_update(self) -> None:
        notice = check_for_update(__version__, self.config)
        if notice is not None:
            self.call_from_thread(self._show_update_notice, notice)

    def _show_update_notice(self, notice: UpdateNotice | None) -> None:
        if notice is None:
            return
        self.notify(notice.message, severity="information", timeout=12)

    def on_competition_list_screen_selected(self, message: CompetitionListScreen.Selected) -> None:
        self._on_competition_selected(message)

    def _on_competition_selected(self, result: CompetitionListScreen.Selected | None) -> None:
        if result is None:
            return
        if result.is_local:
            self.result = result.project_path
            self.exit()
            return
        if not is_valid_slug(result.competition.slug):
            self.notify(
                f"Kaggle returned an invalid competition name: {result.competition.slug!r}",
                severity="error",
                timeout=10,
            )
            return
        existing_dir = existing_project_dir(self.config, result.competition.slug)
        if existing_dir is not None:
            self.push_screen(
                ExistingProjectScreen(result.competition, existing_dir),
                self._on_existing_project_chosen,
            )
            return
        self._start_project_flow(result.competition)

    def _on_existing_project_chosen(self, result: ExistingProjectScreen.Chosen | None) -> None:
        if result is None:
            return
        if result.open_existing:
            self.result = result.project_path
            self.exit()
            return
        self._start_project_flow(result.competition)

    def _start_project_flow(self, competition: Competition) -> None:
        self._file_listing = None
        if not competition.is_joined:
            self.push_screen(
                AccessRequiredScreen(
                    competition,
                    "Please join this competition and accept its rules before downloading data.",
                ),
                self._on_access_resolved,
            )
            return

        self.push_screen(
            ConfirmDownloadScreen(competition),
            self._on_download_confirmed,
        )

    def _on_download_confirmed(self, result: ConfirmDownloadScreen.Confirmed | None) -> None:
        if result is None:
            return
        if result.download_files and not result.access_ok:
            self.push_screen(
                AccessRequiredScreen(result.competition, result.access_details),
                self._on_access_resolved,
            )
            return

        self._file_listing = result.file_listing
        self.push_screen(
            EditorSelectScreen(self.config, result.competition, result.download_files),
            self._on_editor_selected,
        )

    def _on_access_resolved(self, result: AccessRequiredScreen.Resolved | None) -> None:
        if result is None:
            return
        if result.download_files:
            self.push_screen(
                ConfirmDownloadScreen(result.competition),
                self._on_download_confirmed,
            )
            return

        self.push_screen(
            EditorSelectScreen(self.config, result.competition, result.download_files),
            self._on_editor_selected,
        )

    def _on_editor_selected(self, result: EditorSelectScreen.Selected | None) -> None:
        if result is None:
            return
        project_dir = self.config.kag_path / result.competition.slug
        if needs_prompt(self.config, project_dir):
            self.push_screen(
                InstallPackagesScreen(
                    self.config,
                    result.competition,
                    download_files=result.download_files,
                    editor=result.editor,
                ),
                self._on_install_chosen,
            )
            return
        self._create_project(result.competition, result.download_files, result.editor, None)

    def _on_install_chosen(self, result: InstallPackagesScreen.Chosen | None) -> None:
        if result is None:
            return
        self._create_project(
            result.competition, result.download_files, result.editor, result.install
        )

    def _create_project(
        self,
        competition: Competition,
        download_files: bool,
        editor: str | None,
        install: bool | None,
    ) -> None:
        self.push_screen(
            CreatingProjectScreen(
                self.config,
                competition,
                download_files=download_files,
                editor=editor,
                install_environment=install,
                file_listing=self._file_listing,
            ),
            self._on_project_created,
        )

    def _on_project_created(self, result: CreatingProjectScreen.Finished | None) -> None:
        if result is None:
            return
        if result.cancelled:
            self.notify("Project setup cancelled.", timeout=5)
            return
        if result.error is not None or result.project_path is None:
            self.result = None
            self.notify(result.error or "Project creation failed", severity="error", timeout=10)
            self.push_screen(
                ConfirmDownloadScreen(result.competition),
                self._on_download_confirmed,
            )
            return

        self.result = result.project_path
        self.messages.extend(result.warnings)
        if result.environment is not None:
            message = follow_up(result.environment, self.config.kag_path / result.competition.slug)
            if message:
                self.messages.append(message)
        self.exit()
