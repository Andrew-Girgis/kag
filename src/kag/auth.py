from __future__ import annotations

import json
import os
import sys
from pathlib import Path

KAGGLE_LOGIN_HINT = "run `kag login` or set KAGGLE_API_TOKEN"
AUTH_ERROR_MARKERS = ("authenticat", "unauthorized", "401")


def is_auth_error(text: str | None) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in AUTH_ERROR_MARKERS)


def _kaggle_config_dir() -> Path:
    config_dir = os.environ.get("KAGGLE_CONFIG_DIR")
    if config_dir:
        return Path(config_dir).expanduser()
    default_dir = Path.home() / ".kaggle"
    if sys.platform.startswith("linux") and not default_dir.exists():
        xdg_config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return Path(xdg_config) / "kaggle"
    return default_dir


def _has_text(path: Path) -> bool:
    try:
        return bool(path.read_text().strip())
    except OSError:
        return False


def _read_kaggle_json(path: Path) -> tuple[dict[str, object], str | None]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}, f"{path} is empty or not valid JSON"
    if not isinstance(data, dict):
        return {}, f"{path} is not a JSON object"
    return data, None


def kaggle_auth_status() -> tuple[bool, str]:
    signed_in, details, _ = _credential_status()
    return signed_in, details


def browser_sign_in_blocker() -> str | None:
    signed_in, _, blocker = _credential_status()
    return blocker if signed_in else None


def _legacy_status() -> tuple[str | None, str | None, list[str]]:
    problems: list[str] = []
    file_values: dict[str, object] = {}
    kaggle_json = _kaggle_config_dir() / "kaggle.json"
    if kaggle_json.exists():
        file_values, problem = _read_kaggle_json(kaggle_json)
        if problem:
            problems.append(problem)

    env_username = os.environ.get("KAGGLE_USERNAME")
    env_key = os.environ.get("KAGGLE_KEY")
    if (env_username or file_values.get("username")) and (env_key or file_values.get("key")):
        if env_username and env_key:
            return (
                "KAGGLE_USERNAME + KAGGLE_KEY",
                "Kaggle uses the KAGGLE_USERNAME and KAGGLE_KEY variables before browser "
                "sign-in. Unset them or set a new key, then restart kag.",
                problems,
            )
        if not env_username and not env_key:
            return (
                f"{kaggle_json} (legacy)",
                f"Kaggle uses {kaggle_json} before browser sign-in. Delete it or replace "
                "its key, then choose Check again.",
                problems,
            )
        env_name = "KAGGLE_USERNAME" if env_username else "KAGGLE_KEY"
        return (
            f"{kaggle_json} + {env_name} (legacy)",
            f"Kaggle uses {kaggle_json} and the {env_name} variable before browser "
            f"sign-in. Delete {kaggle_json} and unset {env_name}, then restart kag.",
            problems,
        )
    if kaggle_json.exists() and not problems:
        problems.append(f"{kaggle_json} is missing username or key")
    return None, None, problems


def _credential_status() -> tuple[bool, str, str | None]:
    kaggle_home = Path.home() / ".kaggle"
    legacy_details, legacy_hint, problems = _legacy_status()

    if os.environ.get("KAGGLE_API_TOKEN"):
        return True, "KAGGLE_API_TOKEN", legacy_hint
    for token_name in ("access_token", "access_token.txt"):
        token_path = kaggle_home / token_name
        if _has_text(token_path):
            return True, str(token_path), legacy_hint

    if legacy_details:
        return True, legacy_details, legacy_hint

    oauth_credentials = kaggle_home / "credentials.json"
    if _has_text(oauth_credentials):
        return True, f"{oauth_credentials} (kaggle auth login)", None

    problems.append(f"no credentials found; {KAGGLE_LOGIN_HINT}")
    return False, "; ".join(problems), None
