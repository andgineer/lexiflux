"""The built app of a release: git has only its sources, and a container cannot build it."""

import io
import tarfile
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
from django.conf import settings

from lexiflux.__about__ import UNKNOWN, __version__

ARCHIVE_URL = "https://github.com/andgineer/lexiflux/releases/download/{tag}/lexiflux-app.tar.gz"
LATEST_ARCHIVE_URL = (
    "https://github.com/andgineer/lexiflux/releases/latest/download/lexiflux-app.tar.gz"
)
LATEST = "the latest release"
FOLDER = "app"
# The page last: until it is there, the page of the working version needs only its own files.
PAGES = ("sw.js", "index.html")
TIMEOUT_SECONDS = 60


class AppReleaseError(Exception):
    """The app of the release cannot be had; what was there is untouched."""


def is_missing() -> bool:
    return not all((Path(settings.WEBAPP_DIR) / name).is_file() for name in PAGES)


def _fetch(url: str) -> bytes:
    """`timeout` limits each read only, and the server does not start before the end."""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    content = bytearray()
    with httpx.stream("GET", url, follow_redirects=True, timeout=TIMEOUT_SECONDS) as answer:
        answer.raise_for_status()
        for part in answer.iter_bytes():
            content += part
            if time.monotonic() > deadline:
                raise httpx.ReadTimeout(f"not finished in {TIMEOUT_SECONDS} seconds")
    return bytes(content)


@contextmanager
def downloaded(tag: str) -> Iterator[Path]:
    """The whole app of the release, unpacked beside the working one."""
    try:
        url = LATEST_ARCHIVE_URL if tag == LATEST else ARCHIVE_URL.format(tag=tag)
        archive_bytes = _fetch(url)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == httpx.codes.NOT_FOUND:
            raise AppReleaseError(
                f"The release {tag} has no app yet. A new release gets it within an hour.",
            ) from exc
        raise AppReleaseError(f"The app of {tag} was not downloaded: {exc}") from exc
    except httpx.HTTPError as exc:
        raise AppReleaseError(f"The app of {tag} was not downloaded: {exc}") from exc

    beside = Path(settings.WEBAPP_DIR).parent
    beside.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".app-", dir=beside) as folder:
        try:
            with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
                archive.extractall(folder, filter="data")
        except (tarfile.TarError, EOFError, OSError) as exc:
            raise AppReleaseError(f"The archive with the app of {tag} is broken: {exc}") from exc
        unpacked = Path(folder) / FOLDER
        if not all((unpacked / name).is_file() for name in PAGES):
            raise AppReleaseError(f"The archive with the app of {tag} is not complete.")
        yield unpacked


def install(unpacked: Path) -> None:
    """File by file: Docker cannot rename a folder that comes with the image."""
    app = Path(settings.WEBAPP_DIR)
    names = [path.relative_to(unpacked) for path in unpacked.rglob("*") if path.is_file()]
    pages = [Path(name) for name in PAGES]
    for name in [*(name for name in names if name not in pages), *pages]:
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (unpacked / name).replace(app / name)
    for path in list(app.rglob("*")):
        if path.is_file() and path.relative_to(app) not in names:
            path.unlink()


def install_missing() -> bool:
    """Whether it was missing."""
    if not is_missing():
        return False
    # An update from before the releases had the app leaves the latest code and no version.
    release = __version__.partition("+")[0]
    with downloaded(LATEST if release == UNKNOWN else f"v{release}") as unpacked:
        install(unpacked)
    return True
