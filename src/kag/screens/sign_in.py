from __future__ import annotations

from rich.text import Text
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Label, ListItem, ListView, Static

from .. import auth, login

MISSING = "missing"
REJECTED = "rejected"
TOKEN_URL = "https://www.kaggle.com/settings/api"
CODE_OPTION = "Sign in with a code (SSH or remote)"
BROWSER_NOTICE = (
    "Signing in to Kaggle in your browser. kag will come back when you're done.\n"
    'If the browser shows "localhost refused to connect", press Ctrl+C here and choose '
    f"{CODE_OPTION}.\n"
)
CODE_NOTICE = (
    "Signing in to Kaggle with a code. Open the link below in any browser, sign in, then "
    "paste the code it shows here.\nPress Ctrl+C to go back to kag.\n"
)


def kaggle_sign_in(app: App, args: list[str]) -> int | None:
    notice = CODE_NOTICE if login.CODE_FLOW_FLAG in args else BROWSER_NOTICE
    try:
        with app.suspend():
            print(notice, flush=True)
            return login.run_kaggle_login(args)
    except SuspendNotSupported:
        return None


def token_help() -> Text:
    text = Text()
    text.append("Use an API token\n", style="bold")
    text.append("1. Open ")
    text.append(TOKEN_URL, style="bold cyan")
    text.append(" and click Generate New Token under API.\n")
    text.append("2. Save the token, and nothing else, in the file ")
    text.append("~/.kaggle/access_token", style="bold")
    text.append(" (create the .kaggle folder if needed).\n")
    text.append("3. Choose Check again below.\n")
    text.append("You can also set KAGGLE_API_TOKEN before starting kag.", style="dim")
    return text


class SignInScreen(Screen):
    BINDINGS = [
        Binding("escape", "quit", "Quit", show=True),
    ]

    class Finished:
        def __init__(self, signed_in: bool):
            self.signed_in = signed_in

    def __init__(self, reason: str = MISSING, details: str = "", **kwargs):
        super().__init__(**kwargs)
        self.reason = reason
        self.details = details
        self._blocker: str | None = None
        self._remote_reason = login.remote_session_reason()

    def compose(self) -> ComposeResult:
        with Vertical(id="sign-in-dialog"):
            if self.reason == REJECTED:
                yield Static("Sign in to Kaggle again", id="sign-in-title")
                yield Static(
                    "Kaggle didn't accept your saved sign-in. It may have expired or been revoked.",
                    id="sign-in-guidance",
                )
            else:
                yield Static("Sign in to Kaggle", id="sign-in-title")
                yield Static(
                    "kag needs your Kaggle account to list competitions and download their "
                    "data. You only need to do this once.",
                    id="sign-in-guidance",
                )
            yield Static(self._details_text(), id="sign-in-details")
            yield Static(self._remote_text(), id="sign-in-remote")
            yield Static("", id="sign-in-source")
            yield Static(token_help(), id="sign-in-token")
            yield Static("", id="sign-in-status")
            browser = ListItem(Label("Sign in with your browser"), id="opt-browser")
            code = ListItem(Label(CODE_OPTION), id="opt-code")
            yield ListView(
                *((code, browser) if self._remote_reason else (browser, code)),
                ListItem(Label("Use an API token instead"), id="opt-token"),
                ListItem(Label("Check again"), id="opt-check"),
                ListItem(Label("Quit"), id="opt-quit"),
                id="sign-in-options",
            )

    def on_mount(self) -> None:
        self.query_one("#sign-in-token", Static).display = False
        self.query_one("#sign-in-details", Static).display = bool(self._details_text())
        self.query_one("#sign-in-remote", Static).display = bool(self._remote_reason)
        self.query_one("#sign-in-status", Static).display = False
        self._refresh_blocker()
        options = self.query_one("#sign-in-options", ListView)
        options.index = 0
        options.focus()

    def _details_text(self) -> str:
        if not self.details or self.details.startswith("no credentials found"):
            return ""
        return f"Kaggle said: {self.details}"

    def _remote_text(self) -> str:
        if not self._remote_reason:
            return ""
        return f"{self._remote_reason} Sign in with a code instead."

    def _refresh_blocker(self) -> None:
        self._blocker = auth.browser_sign_in_blocker() if self.reason == REJECTED else None
        source = self.query_one("#sign-in-source", Static)
        source.update(self._blocker or "")
        source.display = bool(self._blocker)

    def _set_status(self, message: str) -> None:
        status = self.query_one("#sign-in-status", Static)
        status.update(message)
        status.display = bool(message)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        item_id = event.item.id
        if item_id == "opt-browser":
            self._sign_in(code=False)
        elif item_id == "opt-code":
            self._sign_in(code=True)
        elif item_id == "opt-token":
            self.query_one("#sign-in-token", Static).display = True
            self._set_status("")
        elif item_id == "opt-check":
            self._check_again()
        elif item_id == "opt-quit":
            self.action_quit()

    def _sign_in(self, code: bool) -> None:
        args = ["--force"] if self.reason == REJECTED else []
        if code:
            args.append(login.CODE_FLOW_FLAG)
        returncode = kaggle_sign_in(self.app, args)
        if returncode is None:
            command = "kag login --code" if code else "kag login"
            self._set_status(
                f"kag can't open the sign-in here. Run `{command}` in another terminal, "
                "then choose Check again."
            )
            return
        if returncode == login.LOGIN_CANCELLED:
            self._set_status(
                "Sign-in cancelled."
                if code
                else 'Sign-in cancelled. If the browser showed "localhost refused to connect", '
                f"choose {CODE_OPTION}."
            )
            return
        signed_in, details = auth.kaggle_auth_status()
        self._refresh_blocker()
        if signed_in and self._blocker:
            self._set_status("Sign-in finished, but Kaggle won't use it yet.")
            return
        if signed_in and (returncode == 0 or self.reason == MISSING):
            self.dismiss(SignInScreen.Finished(signed_in=True))
            return
        self._set_status(
            "Sign-in didn't finish. Try again, or use an API token instead."
            if signed_in or details.startswith("no credentials found")
            else f"Sign-in didn't finish: {details}"
        )

    def _check_again(self) -> None:
        signed_in, details = auth.kaggle_auth_status()
        self._refresh_blocker()
        if signed_in:
            self.dismiss(SignInScreen.Finished(signed_in=True))
            return
        self._set_status(
            "Still no Kaggle credentials found."
            if details.startswith("no credentials found")
            else f"Still not signed in: {details}"
        )

    def action_quit(self) -> None:
        self.dismiss(SignInScreen.Finished(signed_in=False))
