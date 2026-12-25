import csv
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import kaggle_sdk


NEXT_PAGE_TOKEN_PREFIX = "Next Page Token = "
NO_COMPETITIONS_MESSAGE = "No competitions found"
FILE_LIST_PAGE_SIZE = 200
DOWNLOAD_POLL_SECONDS = 0.5
DOWNLOAD_CANCELLED = "Download cancelled"
MAX_FILE_LIST_PAGES = 50


KAGGLE_CLI_MISSING = "The Kaggle CLI bundled with kag is missing; reinstall kag"


KAGGLE_CLI_BOOTSTRAP = (
    "import sys; sys.argv[0] = 'kaggle'; from kaggle.cli import main; sys.exit(main())"
)


def kaggle_command(*args: str) -> list[str]:
    return [sys.executable, "-P", "-c", KAGGLE_CLI_BOOTSTRAP, *args]


def bundled_kaggle_available() -> bool:
    return importlib.util.find_spec("kaggle") is not None


class KaggleFetchError(RuntimeError):
    pass


def _extract_slug(ref: str) -> str:
    if ref.startswith("http"):
        return ref.rstrip("/").split("/")[-1]
    return ref


def _humanize_slug(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


@dataclass
class Competition:
    slug: str
    title: str
    deadline: str
    reward: str
    team_count: str
    has_data: bool = False
    is_joined: bool = False

    @property
    def display_title(self) -> str:
        if self.title == self.slug or not self.title:
            return _humanize_slug(self.slug)[:60]
        return self.title[:60]

    @property
    def safe_id(self) -> str:
        slug = self.slug
        return "".join(c if c.isalnum() or c in "-_" else "-" for c in slug)


@dataclass
class LocalProject:
    name: str
    path: str
    modified_days_ago: float

    @property
    def display_title(self) -> str:
        return self.name[:60]


@dataclass(frozen=True)
class DownloadResult:
    success: bool
    details: str
    files: tuple[str, ...] = ()
    cancelled: bool = False


@dataclass(frozen=True)
class CompetitionFile:
    name: str
    size: int | None = None

    @property
    def display_size(self) -> str:
        if self.size is None:
            return "unknown size"
        size = float(self.size)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                if unit == "B":
                    return f"{int(size)} {unit}"
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{size:.1f} GB"


@dataclass(frozen=True)
class FileListResult:
    success: bool
    files: tuple[CompetitionFile, ...] = ()
    details: str = ""
    truncated: bool = False


def _first_detail_line(stdout: str, stderr: str) -> str:
    details = (stderr or stdout or "").strip()
    if details:
        return details.splitlines()[0]
    return ""


def _csv_payload(text: str, expected_header: str) -> str:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.startswith(expected_header):
            return "\n".join(lines[index:])
    return text


def _next_page_token(text: str, expected_header: str) -> str | None:
    for line in text.splitlines():
        if line.startswith(expected_header):
            return None
        if line.startswith(NEXT_PAGE_TOKEN_PREFIX):
            return line.removeprefix(NEXT_PAGE_TOKEN_PREFIX).strip() or None
    return None


def list_competitions_page(
    group: str = "general",
    search: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[Competition], bool]:
    try:
        listed, has_more = kaggle_sdk.list_competitions(
            group=group, page=page, page_size=page_size, search=search
        )
    except kaggle_sdk.KaggleSdkError:
        return _list_competitions_page_cli(group, search, page, page_size)
    competitions = [
        Competition(
            slug=item.slug,
            title=item.title,
            deadline=item.deadline,
            reward=item.reward,
            team_count=str(item.team_count),
            is_joined=item.user_has_entered,
        )
        for item in listed
    ]
    return competitions, has_more


def _list_competitions_page_cli(
    group: str,
    search: str | None,
    page: int,
    page_size: int,
) -> tuple[list[Competition], bool]:
    cmd = kaggle_command(
        "competitions", "list", "--csv", "--page-size", str(page_size), "--page", str(page)
    )
    if group:
        cmd.extend(["--group", group])
    if search:
        cmd.extend(["-s", search])

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            details = (result.stderr or result.stdout or "").strip()
            if details:
                details = details.splitlines()[0]
            raise KaggleFetchError(details or "Kaggle competitions could not be loaded")
    except FileNotFoundError as exc:
        raise KaggleFetchError(KAGGLE_CLI_MISSING) from exc
    except subprocess.TimeoutExpired as exc:
        raise KaggleFetchError("Kaggle competitions request timed out") from exc

    stdout = result.stdout or ""
    if stdout.strip() == NO_COMPETITIONS_MESSAGE:
        return [], False

    competitions = []
    reader = csv.DictReader(io.StringIO(_csv_payload(stdout, "ref,")))
    if reader.fieldnames is None:
        raise KaggleFetchError("Kaggle competitions response was not valid CSV")
    if "ref" not in reader.fieldnames:
        raise KaggleFetchError("Kaggle competitions response was not valid CSV")
    for row in reader:
        ref = (row.get("ref") or "").strip()
        if not ref:
            continue
        slug = _extract_slug(ref)
        competitions.append(
            Competition(
                slug=slug,
                title=(row.get("title") or slug).strip(),
                deadline=(row.get("deadline") or "").strip(),
                reward=(row.get("reward") or "").strip(),
                team_count=(row.get("teamCount") or "0").strip(),
                is_joined=(row.get("userHasEntered") or "").strip().lower() == "true",
            )
        )
    has_more = _next_page_token(stdout, "ref,") is not None or len(competitions) >= page_size
    return competitions, has_more


def list_competitions(
    group: str = "general",
    search: str | None = None,
    page: int = 1,
    page_size: int = 200,
) -> list[Competition]:
    competitions, _ = list_competitions_page(
        group=group,
        search=search,
        page=page,
        page_size=page_size,
    )
    return competitions


def list_entered_competitions() -> list[Competition]:
    return list_competitions(group="entered")


def list_competition_files(slug: str) -> FileListResult:
    files: list[CompetitionFile] = []
    page_token: str | None = None
    seen_tokens: set[str] = set()

    for _ in range(MAX_FILE_LIST_PAGES):
        cmd = kaggle_command(
            "competitions", "files", "-v", slug, "--page-size", str(FILE_LIST_PAGE_SIZE)
        )
        if page_token:
            cmd.extend(["--page-token", page_token])
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                details = _first_detail_line(result.stdout, result.stderr)
                return FileListResult(
                    False, details=details or "Competition files could not be listed"
                )
        except subprocess.TimeoutExpired:
            return FileListResult(False, details="Kaggle files request timed out")
        except FileNotFoundError:
            return FileListResult(False, details=KAGGLE_CLI_MISSING)

        reader = csv.DictReader(io.StringIO(_csv_payload(result.stdout, "name,")))
        if reader.fieldnames is None or "name" not in reader.fieldnames:
            return FileListResult(False, details="Kaggle files response was not valid CSV")
        for row in reader:
            name = (row.get("name") or "").strip()
            if name:
                size_text = (row.get("size") or "").strip()
                size = int(size_text) if size_text.isdigit() else None
                files.append(CompetitionFile(name=name, size=size))

        page_token = _next_page_token(result.stdout, "name,")
        if page_token is None or page_token in seen_tokens:
            return FileListResult(True, tuple(files))
        seen_tokens.add(page_token)

    return FileListResult(
        True,
        tuple(files),
        details=f"Listing stopped after {len(files)} files",
        truncated=True,
    )


def get_competition_files(slug: str) -> list[str]:
    result = list_competition_files(slug)
    if result.success:
        return [file.name for file in result.files]
    return []


def _top_level_size(path: Path) -> int:
    total = 0
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if entry.is_file():
                        total += entry.stat().st_size
                except OSError:
                    continue
    except OSError:
        return total
    return total


def _stop_process(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def download_competition(
    slug: str,
    path: str,
    progress: Callable[[int], None] | None = None,
    cancel: threading.Event | None = None,
) -> DownloadResult:
    cmd = kaggle_command("competitions", "download", "-q", slug, "-p", path)
    target = Path(path)
    if cancel is not None and cancel.is_set():
        return DownloadResult(False, DOWNLOAD_CANCELLED, cancelled=True)

    with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
        try:
            process = subprocess.Popen(cmd, stdout=stdout_file, stderr=stderr_file)
        except FileNotFoundError:
            return DownloadResult(False, KAGGLE_CLI_MISSING)

        try:
            while True:
                try:
                    returncode = process.wait(timeout=DOWNLOAD_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    if cancel is not None and cancel.is_set():
                        _stop_process(process)
                        return DownloadResult(False, DOWNLOAD_CANCELLED, cancelled=True)
                    if progress is not None:
                        progress(_top_level_size(target))
        except BaseException:
            if process.poll() is None:
                _stop_process(process)
            raise

        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read().decode(errors="replace")
        stderr = stderr_file.read().decode(errors="replace")

    if returncode != 0:
        details = _first_detail_line(stdout, stderr)
        return DownloadResult(False, details or "Kaggle download failed")

    downloaded_files = tuple(sorted(p.name for p in target.iterdir() if p.is_file()))
    if not downloaded_files:
        return DownloadResult(False, "Kaggle download completed but no files were found")

    return DownloadResult(True, "Download completed", downloaded_files)


def check_competition_access(slug: str) -> tuple[bool, str]:
    cmd = kaggle_command("competitions", "files", "-v", slug)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False, "Unable to run kaggle access check"

    if result.returncode == 0:
        return True, "Access confirmed"

    details = (result.stderr or result.stdout or "").strip()
    if details:
        details = details.splitlines()[0]
    return False, details or "Competition access denied"


SLUG_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def is_valid_slug(slug: str) -> bool:
    return bool(SLUG_PATTERN.fullmatch(slug))


def open_competition_in_browser(slug: str) -> None:
    open_competition_page(slug, "overview")
    open_competition_page(slug, "rules")


def open_competition_page(slug: str, page: str) -> None:
    if not is_valid_slug(slug):
        raise ValueError(f"Invalid competition slug: {slug!r}")
    base = f"https://www.kaggle.com/competitions/{slug}"
    webbrowser.open_new_tab(f"{base}/{page}")


def ensure_competition_access(
    slug: str,
    retries: int = 6,
    wait_seconds: int = 4,
) -> tuple[bool, str]:
    access_ok, details = check_competition_access(slug)
    if access_ok:
        return True, details

    open_competition_in_browser(slug)
    for _ in range(retries):
        time.sleep(wait_seconds)
        access_ok, details = check_competition_access(slug)
        if access_ok:
            return True, "Access confirmed after browser join"

    return False, details


def get_competition_description(slug: str) -> str:
    cmd = kaggle_command("competitions", "list", "--csv", "-s", slug)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            return ""
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return ""

    reader = csv.DictReader(io.StringIO(result.stdout))
    for row in reader:
        if row.get("ref", "").strip() == slug:
            desc = row.get("description", "").strip()
            if desc:
                return desc
    return ""
