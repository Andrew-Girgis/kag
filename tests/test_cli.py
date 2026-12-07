from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kag import __version__, cli
from kag.auth import browser_sign_in_blocker
from kag.kaggle_api import KAGGLE_CLI_BOOTSTRAP


def test_help_output_does_not_require_kaggle(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_if_called() -> str | None:
        raise AssertionError("help should not check Kaggle setup")

    monkeypatch.setattr(cli.sys, "argv", ["kag", "--help"])
    monkeypatch.setattr(cli, "check_kaggle_cli", fail_if_called)

    cli.main()

    captured = capsys.readouterr()
    assert captured.out == cli.HELP_TEXT + "\n"
    assert captured.err == ""


def test_short_help_matches_long_help(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_if_called() -> str | None:
        raise AssertionError("help should not check Kaggle setup")

    monkeypatch.setattr(cli.sys, "argv", ["kag", "-h"])
    monkeypatch.setattr(cli, "check_kaggle_cli", fail_if_called)

    cli.main()

    assert capsys.readouterr().out == cli.HELP_TEXT + "\n"


def test_help_takes_precedence_over_search_query(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_if_called(*args: object, **kwargs: object) -> object:
        raise AssertionError("help should not launch the TUI")

    monkeypatch.setattr(cli.sys, "argv", ["kag", "--help", "titanic"])
    monkeypatch.setattr(cli, "check_kaggle_cli", lambda: None)
    monkeypatch.setattr(cli, "Config", fail_if_called)

    cli.main()

    assert capsys.readouterr().out == cli.HELP_TEXT + "\n"


def test_version_output_is_not_mixed_with_update_notice(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli.sys, "argv", ["kag", "--version"])

    cli.main()

    assert capsys.readouterr().out == f"kag {__version__}\n"


def test_init_output_is_shell_code_only(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli.sys, "argv", ["kag", "--init"])

    cli.main()

    output = capsys.readouterr().out
    assert output.startswith("kag() {")
    assert "Update available" not in output
    assert "is available" not in output


@pytest.fixture
def kaggle_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (
        "KAGGLE_API_TOKEN",
        "KAGGLE_USERNAME",
        "KAGGLE_KEY",
        "KAGGLE_CONFIG_DIR",
        "XDG_CONFIG_HOME",
        "KAG_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_auth_status_reports_missing_credentials(kaggle_home: Path) -> None:
    ok, details = cli._kaggle_auth_status()

    assert ok is False
    assert "kag login" in details


def test_auth_status_rejects_empty_kaggle_json(kaggle_home: Path) -> None:
    _write(kaggle_home / ".kaggle" / "kaggle.json", "")

    ok, details = cli._kaggle_auth_status()

    assert ok is False
    assert "empty or not valid JSON" in details


def test_auth_status_rejects_kaggle_json_without_key(kaggle_home: Path) -> None:
    _write(kaggle_home / ".kaggle" / "kaggle.json", '{"username": "someone"}')

    ok, details = cli._kaggle_auth_status()

    assert ok is False
    assert "missing username or key" in details


@pytest.mark.parametrize("setup", ["none", "oauth", "token_file", "token_env"])
def test_no_blocker_when_kaggle_can_fall_back_to_browser_sign_in(
    kaggle_home: Path, monkeypatch: pytest.MonkeyPatch, setup: str
) -> None:
    kaggle_dir = kaggle_home / ".kaggle"
    if setup != "none":
        _write(kaggle_dir / "credentials.json", '{"refresh_token": "x"}')
    if setup == "token_file":
        _write(kaggle_dir / "access_token", "inactive")
    elif setup == "token_env":
        monkeypatch.setenv("KAGGLE_API_TOKEN", "inactive")

    assert browser_sign_in_blocker() is None


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        ("kaggle_json", [".kaggle/kaggle.json before", "Delete it or replace its key"]),
        ("legacy_env", ["KAGGLE_USERNAME and KAGGLE_KEY variables", "restart kag"]),
        ("mixed", [".kaggle/kaggle.json and the KAGGLE_KEY variable", "restart kag"]),
        ("token_over_kaggle_json", [".kaggle/kaggle.json before", "replace its key"]),
        ("token_env_over_legacy_env", ["KAGGLE_USERNAME and KAGGLE_KEY", "restart kag"]),
    ],
)
def test_blocker_names_legacy_keys_that_outrank_browser_sign_in(
    kaggle_home: Path, monkeypatch: pytest.MonkeyPatch, setup: str, expected: list[str]
) -> None:
    kaggle_dir = kaggle_home / ".kaggle"
    _write(kaggle_dir / "credentials.json", '{"refresh_token": "x"}')
    if setup in ("kaggle_json", "token_over_kaggle_json"):
        _write(kaggle_dir / "kaggle.json", '{"username": "someone", "key": "revoked"}')
    if setup == "token_over_kaggle_json":
        _write(kaggle_dir / "access_token", "inactive")
    if setup in ("legacy_env", "token_env_over_legacy_env"):
        monkeypatch.setenv("KAGGLE_USERNAME", "someone")
        monkeypatch.setenv("KAGGLE_KEY", "revoked")
    if setup == "token_env_over_legacy_env":
        monkeypatch.setenv("KAGGLE_API_TOKEN", "inactive")
    if setup == "mixed":
        _write(kaggle_dir / "kaggle.json", '{"username": "someone"}')
        monkeypatch.setenv("KAGGLE_KEY", "revoked")

    blocker = browser_sign_in_blocker()

    assert blocker is not None
    assert blocker.startswith("Kaggle uses ")
    assert "before browser sign-in" in blocker
    for text in expected:
        assert text in blocker


def test_auth_status_accepts_valid_kaggle_json(kaggle_home: Path) -> None:
    _write(kaggle_home / ".kaggle" / "kaggle.json", '{"username": "someone", "key": "abc"}')

    ok, details = cli._kaggle_auth_status()

    assert ok is True
    assert details.endswith("(legacy)")


def test_auth_status_reads_kaggle_config_dir_verbatim_like_kaggle(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(kaggle_home)
    _write(kaggle_home / "custom" / "kaggle.json", '{"username": "home", "key": "abc"}')
    _write(kaggle_home / "~" / "custom" / "kaggle.json", '{"username": "literal", "key": "abc"}')
    monkeypatch.setenv("KAGGLE_CONFIG_DIR", "~/custom")

    ok, details = cli._kaggle_auth_status()

    assert ok is True
    assert details == "~/custom/kaggle.json (legacy)"


def test_auth_status_respects_kaggle_config_dir(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_dir = kaggle_home / "custom-kaggle"
    _write(config_dir / "kaggle.json", '{"username": "someone", "key": "abc"}')
    monkeypatch.setenv("KAGGLE_CONFIG_DIR", str(config_dir))

    ok, details = cli._kaggle_auth_status()

    assert ok is True
    assert str(config_dir / "kaggle.json") in details


@pytest.mark.parametrize("token_name", ["access_token", "access_token.txt"])
def test_auth_status_accepts_access_token_file(kaggle_home: Path, token_name: str) -> None:
    _write(kaggle_home / ".kaggle" / token_name, "token-value\n")

    ok, details = cli._kaggle_auth_status()

    assert ok is True
    assert details == str(kaggle_home / ".kaggle" / token_name)


def test_auth_status_accepts_oauth_login_even_with_empty_kaggle_json(kaggle_home: Path) -> None:
    _write(kaggle_home / ".kaggle" / "kaggle.json", "")
    _write(kaggle_home / ".kaggle" / "credentials.json", '{"refresh_token": "x"}')

    ok, details = cli._kaggle_auth_status()

    assert ok is True
    assert "kaggle auth login" in details


def test_auth_status_accepts_environment_credentials(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KAGGLE_USERNAME", "someone")
    monkeypatch.setenv("KAGGLE_KEY", "abc")

    assert cli._kaggle_auth_status() == (True, "KAGGLE_USERNAME + KAGGLE_KEY")


@pytest.mark.parametrize(
    ("file_values", "env", "expected_suffix"),
    [
        ('{"username": "someone"}', {"KAGGLE_KEY": "abc"}, "+ KAGGLE_KEY (legacy)"),
        ('{"key": "abc"}', {"KAGGLE_USERNAME": "someone"}, "+ KAGGLE_USERNAME (legacy)"),
    ],
)
def test_auth_status_merges_kaggle_json_with_environment(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_values: str,
    env: dict[str, str],
    expected_suffix: str,
) -> None:
    _write(kaggle_home / ".kaggle" / "kaggle.json", file_values)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    ok, details = cli._kaggle_auth_status()

    assert ok is True
    assert details.endswith(expected_suffix)


def test_auth_status_reports_incomplete_kaggle_json_without_env(kaggle_home: Path) -> None:
    _write(kaggle_home / ".kaggle" / "kaggle.json", '{"key": "abc"}')

    ok, details = cli._kaggle_auth_status()

    assert ok is False
    assert "missing username or key" in details


def test_check_kaggle_cli_does_not_block_on_missing_static_credentials(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")

    assert cli.check_kaggle_cli() is None


def test_check_kaggle_cli_reports_missing_bundled_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "bundled_kaggle_available", lambda: False)

    assert "reinstall kag" in (cli.check_kaggle_cli() or "")


def test_check_kaggle_cli_does_not_need_kaggle_on_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)

    assert cli.check_kaggle_cli() is None


def test_kaggle_commands_use_the_bundled_cli() -> None:
    assert cli.kaggle_command("auth", "login") == [
        sys.executable,
        "-P",
        "-c",
        KAGGLE_CLI_BOOTSTRAP,
        "auth",
        "login",
    ]


def test_doctor_shows_kaggle_auth_error_from_stdout(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        if cmd == cli.kaggle_command("--version"):
            return completed_process(returncode=0, stdout="Kaggle CLI 2.2.4\n", stderr="")
        return completed_process(
            returncode=1,
            stdout="Authentication required to call the Kaggle API.\n\nFirst, ...\n",
            stderr="",
        )

    monkeypatch.setattr(cli.shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    exit_code = cli.doctor_command(json_output=True)

    checks = {check["name"]: check for check in json.loads(capsys.readouterr().out)["checks"]}
    assert exit_code == 1
    probe = checks["kaggle auth probe"]
    assert probe["ok"] is False
    assert probe["details"].startswith("Authentication required to call the Kaggle API.")
    assert "kag login" in probe["details"]


def test_doctor_reports_bundled_cli(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        if cmd == cli.kaggle_command("--version"):
            return completed_process(returncode=0, stdout="Kaggle CLI 2.2.4\n", stderr="")
        return completed_process(returncode=0, stdout="ref,deadline\n", stderr="")

    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    cli.doctor_command(json_output=True)

    checks = {check["name"]: check for check in json.loads(capsys.readouterr().out)["checks"]}
    assert checks["kaggle CLI"] == {
        "name": "kaggle CLI",
        "ok": True,
        "required": True,
        "status": "ok",
        "details": "bundled with kag (Kaggle CLI 2.2.4)",
    }
    assert checks["kaggle auth probe"]["ok"] is True


def test_doctor_shows_only_the_cli_version_when_kaggle_prints_a_sign_in_banner(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    banner = (
        "Authentication required to call the Kaggle API.\n\nFirst, ...\n    kaggle auth login\n"
    )

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        if cmd == cli.kaggle_command("--version"):
            return completed_process(returncode=0, stdout=f"{banner}Kaggle CLI 2.2.5\n", stderr="")
        return completed_process(returncode=1, stdout=banner, stderr="")

    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    cli.doctor_command(json_output=True)

    checks = {check["name"]: check for check in json.loads(capsys.readouterr().out)["checks"]}
    assert checks["kaggle CLI"]["details"] == "bundled with kag (Kaggle CLI 2.2.5)"


MISSING_SIX = (
    "Traceback (most recent call last):\n"
    '  File "<frozen runpy>", line 189, in _run_module_as_main\n'
    '  File ".../kaggle/models/upload_file.py", line 22, in <module>\n'
    "    import six\n"
    "ModuleNotFoundError: No module named 'six'\n"
)


def test_doctor_fails_the_cli_check_and_shows_the_error_when_the_cli_crashes(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        return completed_process(returncode=1, stdout="", stderr=MISSING_SIX)

    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    exit_code = cli.doctor_command(json_output=True)

    checks = {check["name"]: check for check in json.loads(capsys.readouterr().out)["checks"]}
    assert exit_code == 1
    assert checks["kaggle CLI"]["status"] == "fail"
    assert "No module named 'six'" in checks["kaggle CLI"]["details"]
    assert "uv tool install --force kag" in checks["kaggle CLI"]["details"]
    assert checks["kaggle auth probe"]["details"] == "ModuleNotFoundError: No module named 'six'"


def test_login_runs_bundled_auth_login_then_verifies(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(cmd)
        logged_in = any("login" in call for call in calls)
        if "login" in cmd or logged_in:
            return completed_process(returncode=0, stdout="ref,deadline\n", stderr="")
        return completed_process(returncode=1, stdout="Authentication required", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(cli.sys, "argv", ["kag", "login"])

    cli.main()

    assert calls[0][:6] == cli.kaggle_command("competitions", "list")
    assert calls[1] == cli.kaggle_command("auth", "login")
    assert calls[2][:6] == cli.kaggle_command("competitions", "list")
    assert "Logged in. kag can reach Kaggle." in capsys.readouterr().out


def test_login_when_already_logged_in_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(cmd)
        return completed_process(returncode=0, stdout="ref,deadline\n", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    assert cli.login_command([]) == 0
    assert not any("login" in call for call in calls)
    assert "Already logged in" in capsys.readouterr().out


def test_login_force_runs_login_and_accepts_existing_session(
    monkeypatch: pytest.MonkeyPatch,
    completed_process: type[SimpleNamespace],
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(cmd)
        if "login" in cmd:
            return completed_process(returncode=1, stdout="", stderr="Already logged in")
        return completed_process(returncode=0, stdout="ref,deadline\n", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    assert cli.login_command(["--force"]) == 0
    assert calls[0] == cli.kaggle_command("auth", "login", "--force")


def test_login_reports_cancelled_login(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda cmd, *args, **kwargs: completed_process(returncode=2, stdout="", stderr=""),
    )

    assert cli.login_command([]) == 2
    assert "did not complete" in capsys.readouterr().err


def test_login_reports_rejected_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        if "login" in cmd:
            return completed_process(returncode=0, stdout="", stderr="")
        return completed_process(returncode=1, stdout="401 - Unauthorized", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    assert cli.login_command([]) == 1
    assert "401 - Unauthorized" in capsys.readouterr().err


def test_login_explains_credentials_that_outrank_browser_sign_in(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        if "login" in cmd:
            return completed_process(returncode=0, stdout="", stderr="")
        return completed_process(returncode=1, stdout="401 - Unauthorized", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(
        cli, "browser_sign_in_blocker", lambda: "Kaggle uses ~/.kaggle/kaggle.json first."
    )

    assert cli.login_command(["--force"]) == 1
    err = capsys.readouterr().err
    assert "401 - Unauthorized" in err
    assert "Kaggle uses ~/.kaggle/kaggle.json first." in err


@pytest.mark.parametrize(
    ("args", "login_args"),
    [
        (["--code"], ["--no-launch-browser"]),
        (["--no-launch-browser"], ["--no-launch-browser"]),
        (["--code", "--no-launch-browser", "--force"], ["--no-launch-browser", "--force"]),
    ],
)
def test_login_code_runs_the_paste_code_flow(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
    args: list[str],
    login_args: list[str],
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(cmd)
        if any("login" in call for call in calls):
            return completed_process(returncode=0, stdout="ref,deadline\n", stderr="")
        return completed_process(returncode=1, stdout="Authentication required", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    assert cli.login_command(args) == 0
    login_calls = [call for call in calls if "login" in call]
    assert login_calls == [cli.kaggle_command("auth", "login", *login_args)]
    assert "localhost refused to connect" not in capsys.readouterr().out


def test_login_in_the_browser_says_what_to_do_if_localhost_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    printed_before_login: list[str] = []

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        if "login" in cmd:
            printed_before_login.append(capsys.readouterr().out)
        return completed_process(returncode=0, stdout="ref,deadline\n", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    assert cli.login_command(["--force"]) == 0
    assert len(printed_before_login) == 1
    assert '"localhost refused to connect"' in printed_before_login[0]
    assert "Ctrl+C" in printed_before_login[0]
    assert "`kag login --code`" in printed_before_login[0]


def test_login_ctrl_c_reports_cancelled_sign_in(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(cmd)
        if "login" in cmd:
            os.kill(os.getpid(), signal.SIGINT)
            return completed_process(returncode=0, stdout="", stderr="")
        return completed_process(returncode=1, stdout="Authentication required", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    assert cli.login_command(["--code"]) == 130
    assert "Sign-in cancelled." in capsys.readouterr().err
    assert sum("login" in call for call in calls) == 1
    assert len(calls) == 2


def test_login_help_does_not_run_kaggle(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail_if_called(*args: object, **kwargs: object) -> object:
        raise AssertionError("help should not run kaggle")

    monkeypatch.setattr(cli.subprocess, "run", fail_if_called)

    assert cli.login_command(["--help"]) == 0
    out = capsys.readouterr().out
    assert out == cli.LOGIN_HELP_TEXT + "\n"
    assert "--code" in out
    assert "--no-launch-browser" in out
    assert "localhost refused to connect" in out


def test_main_help_mentions_login_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.run_command(["--help"]) == 0
    assert "kag login [--code]" in capsys.readouterr().out


def test_kaggle_passthrough_runs_bundled_cli_with_arguments(
    monkeypatch: pytest.MonkeyPatch,
    completed_process: type[SimpleNamespace],
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(cmd)
        return completed_process(returncode=7, stdout="", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(
        cli.sys, "argv", ["kag", "kaggle", "competitions", "submit", "-c", "titanic", "--help"]
    )

    with pytest.raises(SystemExit) as exit_info:
        cli.main()

    assert exit_info.value.code == 7
    assert calls == [
        [
            sys.executable,
            "-P",
            "-c",
            KAGGLE_CLI_BOOTSTRAP,
            "competitions",
            "submit",
            "-c",
            "titanic",
            "--help",
        ]
    ]


def test_bundled_cli_ignores_modules_in_the_working_directory() -> None:
    command = cli.kaggle_command("--version")

    assert command[:2] == [sys.executable, "-P"]


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[object]]:
    calls: dict[str, list[object]] = {"tui": [], "doctor": []}
    monkeypatch.setattr(cli, "run_tui", lambda query: calls["tui"].append(query) or 0)
    monkeypatch.setattr(
        cli, "doctor_command", lambda json_output=False: calls["doctor"].append(json_output) or 0
    )
    return calls


@pytest.mark.parametrize(
    ("argv", "query"),
    [
        ([], ""),
        (["titanic"], "titanic"),
        (["house", "prices"], "house prices"),
        (["search", "new"], "new"),
        (["search", "login"], "login"),
        (["search"], ""),
        (["search", "--", "-x", "files"], "-x files"),
        (["search", "titanic", "--", "--json"], "titanic --json"),
    ],
)
def test_search_and_bare_queries_open_the_picker(
    recorded: dict[str, list[object]], argv: list[str], query: str
) -> None:
    assert cli.run_command(argv) == 0
    assert recorded["tui"] == [query]


@pytest.mark.parametrize(
    ("argv", "json_output"),
    [
        (["doctor"], False),
        (["doctor", "--json"], True),
        (["--doctor"], False),
        (["--doctor", "--json"], True),
    ],
)
def test_doctor_command_and_alias(
    recorded: dict[str, list[object]], argv: list[str], json_output: bool
) -> None:
    assert cli.run_command(argv) == 0
    assert recorded["doctor"] == [json_output]
    assert recorded["tui"] == []


@pytest.mark.parametrize("argv", [["init"], ["--init"]])
def test_init_command_and_alias(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.run_command(argv) == 0
    assert capsys.readouterr().out.startswith("kag() {")


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--bogus"], "unknown option: --bogus"),
        (["titanic", "--json"], "unknown option: --json"),
        (["doctor", "--verbose"], "unknown doctor option: --verbose"),
        (["init", "extra"], "init takes no arguments: extra"),
        (["search", "titanic", "--json"], "unknown search option: --json"),
    ],
)
def test_unknown_options_are_usage_errors(
    recorded: dict[str, list[object]],
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    message: str,
) -> None:
    assert cli.run_command(argv) == 2
    assert f"kag: {message}" in capsys.readouterr().err
    assert recorded["tui"] == []
    assert recorded["doctor"] == []


@pytest.mark.parametrize(
    ("argv", "text"),
    [
        (["doctor", "--help"], "DOCTOR_HELP_TEXT"),
        (["search", "-h"], "SEARCH_HELP_TEXT"),
        (["init", "--help"], "INIT_HELP_TEXT"),
        (["--help"], "HELP_TEXT"),
    ],
)
def test_command_help(
    recorded: dict[str, list[object]],
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    text: str,
) -> None:
    assert cli.run_command(argv) == 0
    assert capsys.readouterr().out == getattr(cli, text) + "\n"
    assert recorded["tui"] == []


def test_help_lists_every_command() -> None:
    for command in cli.COMMANDS:
        assert f"kag {command}" in cli.HELP_TEXT
    assert "--doctor" not in cli.HELP_TEXT
    assert "--init" not in cli.HELP_TEXT


@pytest.fixture
def healthy_kaggle(
    kaggle_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    completed_process: type[SimpleNamespace],
) -> Path:
    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        if cmd == cli.kaggle_command("--version"):
            return completed_process(returncode=0, stdout="Kaggle CLI 2.2.4\n", stderr="")
        if cmd[1:2] == ["-c"]:
            return completed_process(returncode=0, stdout=f"{tmp_home}\n", stderr="")
        return completed_process(returncode=0, stdout="ref,deadline\n", stderr="")

    tmp_home = kaggle_home
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(cli, "_kaggle_auth_status", lambda: (True, "KAGGLE_API_TOKEN"))
    monkeypatch.setattr(cli.kaggle_sdk, "sdk_version", lambda: "2.2.4")
    monkeypatch.setattr(cli, "RESULT_FILE", kaggle_home / ".kag_result")
    monkeypatch.setenv("KAG_PATH", str(kaggle_home / "Kaggle"))
    monkeypatch.delenv("ZDOTDIR", raising=False)
    return kaggle_home


def _doctor_json(capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, object]]:
    exit_code = cli.doctor_command(json_output=True)
    return exit_code, json.loads(capsys.readouterr().out)


def test_doctor_passes_without_optional_checks(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)

    exit_code, payload = _doctor_json(capsys)

    checks = {check["name"]: check for check in payload["checks"]}
    assert exit_code == 0
    assert payload["ok"] is True
    for name in ("kag on PATH", "shell hook", "detected editors"):
        assert checks[name]["status"] == "warn"
        assert checks[name]["required"] is False
    assert checks["kaggle CLI"]["status"] == "ok"


def test_doctor_text_output_shows_warn_and_exits_zero(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SHELL", "/bin/bash")
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)

    exit_code = cli.doctor_command()

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "WARN" in out
    assert "FAIL" not in out
    assert "Required checks passed." in out


def test_doctor_fails_when_a_required_check_fails(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "_kaggle_auth_status", lambda: (False, "no credentials"))

    exit_code, payload = _doctor_json(capsys)

    checks = {check["name"]: check for check in payload["checks"]}
    assert exit_code == 1
    assert payload["ok"] is False
    assert checks["kaggle credentials"]["status"] == "fail"


@pytest.mark.parametrize(
    ("shell", "rc_file"),
    [
        ("/bin/zsh", ".zshrc"),
        ("/bin/bash", ".bashrc"),
        ("/bin/bash", ".bash_profile"),
        ("/bin/bash", ".bash_login"),
        ("/opt/homebrew/bin/bash", ".profile"),
        ("", ".bashrc"),
    ],
)
def test_doctor_finds_shell_hook_for_the_users_shell(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    shell: str,
    rc_file: str,
) -> None:
    monkeypatch.setenv("SHELL", shell)
    (healthy_kaggle / rc_file).write_text('eval "$(kag init)"\n')

    _, payload = _doctor_json(capsys)

    hook = next(check for check in payload["checks"] if check["name"] == "shell hook")
    assert hook["status"] == "ok"
    assert hook["details"] == str(healthy_kaggle / rc_file)


def test_doctor_shell_hook_respects_zdotdir(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    zdotdir = healthy_kaggle / "zsh"
    zdotdir.mkdir()
    (zdotdir / ".zshrc").write_text('eval "$(kag --init)"\n')
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setenv("ZDOTDIR", str(zdotdir))

    _, payload = _doctor_json(capsys)

    hook = next(check for check in payload["checks"] if check["name"] == "shell hook")
    assert hook["status"] == "ok"


def test_doctor_asks_zsh_for_an_unexported_zdotdir(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    completed_process: type[SimpleNamespace],
) -> None:
    zdotdir = healthy_kaggle / "zsh"
    zdotdir.mkdir()
    (zdotdir / ".zshrc").write_text('eval "$(kag init)"\n')
    monkeypatch.setenv("SHELL", "/bin/zsh")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(cmd)
        if cmd[:2] == ["/bin/zsh", "-c"]:
            return completed_process(returncode=0, stdout=f"{zdotdir}\n", stderr="")
        return completed_process(returncode=0, stdout="Kaggle CLI 2.2.4\n", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    _, payload = _doctor_json(capsys)

    hook = next(check for check in payload["checks"] if check["name"] == "shell hook")
    assert hook["status"] == "ok"
    assert hook["details"] == str(zdotdir / ".zshrc")
    assert any(cmd[:2] == ["/bin/zsh", "-c"] for cmd in calls)


def test_doctor_follows_bash_login_file_precedence(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SHELL", "/bin/bash")
    (healthy_kaggle / ".bash_profile").write_text("export PATH\n")
    (healthy_kaggle / ".profile").write_text('eval "$(kag init)"\n')

    _, payload = _doctor_json(capsys)

    hook = next(check for check in payload["checks"] if check["name"] == "shell hook")
    assert hook["status"] == "warn"
    assert str(healthy_kaggle / ".bash_profile") in hook["details"]
    assert str(healthy_kaggle / ".profile") not in hook["details"]


def test_doctor_ignores_other_shells_rc_files(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SHELL", "/bin/zsh")
    (healthy_kaggle / ".bashrc").write_text('eval "$(kag init)"\n')

    _, payload = _doctor_json(capsys)

    hook = next(check for check in payload["checks"] if check["name"] == "shell hook")
    assert hook["status"] == "warn"
    assert str(healthy_kaggle / ".zshrc") in hook["details"]


def test_doctor_explains_fish_is_not_supported(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SHELL", "/usr/local/bin/fish")

    exit_code, payload = _doctor_json(capsys)

    hook = next(check for check in payload["checks"] if check["name"] == "shell hook")
    assert exit_code == 0
    assert hook["status"] == "warn"
    assert "fish" in hook["details"]


def test_run_tui_prints_follow_up_messages_after_exit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import kag.tui

    class FakeApp:
        def __init__(self, config: object, initial_query: str) -> None:
            self.result = None
            self.messages = ["Python packages were not installed."]

        def run(self) -> None:
            return None

    monkeypatch.setattr(cli, "check_kaggle_cli", lambda: None)
    monkeypatch.setattr(kag.tui, "KagApp", FakeApp)
    monkeypatch.setattr(cli, "RESULT_FILE", tmp_path / ".kag_result")

    assert cli.run_tui("") == 0
    assert capsys.readouterr().err == "kag: Python packages were not installed.\n"


def test_doctor_warns_about_an_unreadable_config_file(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (healthy_kaggle / ".kag_config.toml").write_text("auto_git = \n")

    exit_code, payload = _doctor_json(capsys)

    checks = {check["name"]: check for check in payload["checks"]}
    assert exit_code == 0
    assert checks["config file"]["status"] == "warn"
    assert "using the defaults" in checks["config file"]["details"]


def test_doctor_warns_when_default_editor_is_not_installed(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (healthy_kaggle / ".kag_config.toml").write_text('default_editor = "cursor"\n')
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)

    _, payload = _doctor_json(capsys)

    checks = {check["name"]: check for check in payload["checks"]}
    assert checks["config file"]["status"] == "ok"
    assert checks["default editor"]["status"] == "warn"
    assert "cursor is not installed" in checks["default editor"]["details"]


def _fake_kag(tmp_path: Path, project: Path) -> Path:
    bin_dir = tmp_path / "bin dir"
    bin_dir.mkdir()
    fake = bin_dir / "kag"
    fake.write_text(
        "#!/bin/sh\n"
        'echo "$KAG_RESULT_FILE" >> "$KAG_TEST_LOG"\n'
        f'printf %s {project} > "$KAG_RESULT_FILE"\n'
    )
    fake.chmod(0o755)
    return fake


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_shell_function_cds_using_a_fresh_result_file_each_run(
    shell: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not shutil.which(shell):
        pytest.skip(f"{shell} not installed")
    project = tmp_path / "Kaggle" / "titanic"
    project.mkdir(parents=True)
    fake = _fake_kag(tmp_path, project)
    monkeypatch.setattr(cli, "_kag_command", lambda: [str(fake)])
    log = tmp_path / "result-files.log"
    temp_dir = tmp_path / "tmp"
    temp_dir.mkdir()

    script = f"{cli.init_command()}\nkag && pwd && kag && pwd"
    completed = subprocess.run(
        [shell, "-c", script],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "TMPDIR": str(temp_dir), "KAG_TEST_LOG": str(log)},
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [str(project.resolve())] * 2
    result_files = log.read_text().splitlines()
    assert len(set(result_files)) == 2
    assert all(Path(path).parent == temp_dir for path in result_files)
    assert list(temp_dir.iterdir()) == []


def test_run_tui_writes_the_result_to_the_requested_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kag.tui

    class FakeApp:
        def __init__(self, config: object, initial_query: str) -> None:
            self.result = "/projects/titanic"
            self.messages: list[str] = []

        def run(self) -> None:
            return None

    result_file = tmp_path / "kag-result.abc123"
    result_file.touch()
    monkeypatch.setattr(cli, "check_kaggle_cli", lambda: None)
    monkeypatch.setattr(kag.tui, "KagApp", FakeApp)
    monkeypatch.setattr(cli, "RESULT_FILE", tmp_path / ".kag_result")
    monkeypatch.setenv("KAG_RESULT_FILE", str(result_file))

    assert cli.run_tui("") == 0
    assert result_file.read_text() == "/projects/titanic"
    assert not (tmp_path / ".kag_result").exists()


def test_run_tui_does_not_follow_a_symlinked_result_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import kag.tui

    class FakeApp:
        def __init__(self, config: object, initial_query: str) -> None:
            self.result = "/projects/titanic"
            self.messages: list[str] = []

        def run(self) -> None:
            return None

    target = tmp_path / "important.txt"
    target.write_text("keep me")
    legacy = tmp_path / ".kag_result"
    legacy.symlink_to(target)
    monkeypatch.setattr(cli, "check_kaggle_cli", lambda: None)
    monkeypatch.setattr(kag.tui, "KagApp", FakeApp)
    monkeypatch.setattr(cli, "RESULT_FILE", legacy)
    monkeypatch.delenv("KAG_RESULT_FILE", raising=False)

    assert cli.run_tui("") == 0
    assert target.read_text() == "keep me"
    assert "couldn't write" in capsys.readouterr().err


def test_init_quotes_an_executable_path_with_spaces(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_kag_command", lambda: ["/Users/me/My Tools/kag"])

    assert "'/Users/me/My Tools/kag' \"$@\"" in cli.init_command()


def test_doctor_checks_the_shell_hooks_result_file_without_probing_tmp(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    temp_dir = healthy_kaggle / "tmp"
    temp_dir.mkdir()
    result_file = temp_dir / "kag-result.abc123"
    result_file.touch()
    (temp_dir / ".kag_write_probe").mkdir()
    monkeypatch.setenv("KAG_RESULT_FILE", str(result_file))

    _, payload = _doctor_json(capsys)

    checks = {check["name"]: check for check in payload["checks"]}
    assert checks["result file writable"]["status"] == "ok"
    assert checks["result file writable"]["details"] == str(result_file)
    assert (temp_dir / ".kag_write_probe").is_dir()


def test_doctor_rejects_a_symlinked_result_file(
    healthy_kaggle: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = healthy_kaggle / "target"
    target.touch()
    link = healthy_kaggle / "kag-result.link"
    link.symlink_to(target)
    monkeypatch.setenv("KAG_RESULT_FILE", str(link))

    _, payload = _doctor_json(capsys)

    checks = {check["name"]: check for check in payload["checks"]}
    assert checks["result file writable"]["status"] == "warn"
