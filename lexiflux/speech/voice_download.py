import hashlib
import io
import os
import tempfile
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException, HTTPMessage
from pathlib import Path
from typing import IO, cast

CHUNK_BYTES = 1024 * 1024
SOCKET_TIMEOUT = 30.0
DEADLINE_SECONDS = 600.0

Opener = Callable[[str, float], io.BufferedIOBase]


class DownloadError(RuntimeError):
    pass


@dataclass(frozen=True)
class PinnedFile:
    url: str
    sha256: str
    size: int


def verified_file(path: Path, pinned: PinnedFile) -> bool:
    if not path.is_file() or path.stat().st_size != pinned.size:
        return False
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == pinned.sha256


class HttpsRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(  # noqa: PLR0913 - urllib's signature
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if not newurl.startswith("https://"):
            raise DownloadError(f"Refusing a non-HTTPS redirect to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


HTTPS_ONLY = urllib.request.build_opener(HttpsRedirects)


def open_url(url: str, timeout: float) -> io.BufferedIOBase:
    if not url.startswith("https://"):
        raise DownloadError(f"Refusing a non-HTTPS download: {url}")
    return cast(io.BufferedIOBase, HTTPS_ONLY.open(url, timeout=timeout))


def _copy(
    response: io.BufferedIOBase,
    output: IO[bytes],
    pinned: PinnedFile,
    clock: Callable[[], float],
) -> str:
    deadline = clock() + DEADLINE_SECONDS
    digest = hashlib.sha256()
    received = 0
    # read1 returns after one network read, so a trickling server cannot hold off the deadline.
    while chunk := response.read1(CHUNK_BYTES):
        received += len(chunk)
        if received > pinned.size:
            raise DownloadError(f"{pinned.url} is larger than its pinned {pinned.size} bytes")
        if clock() > deadline:
            raise DownloadError(f"{pinned.url} took longer than {DEADLINE_SECONDS:.0f} s")
        digest.update(chunk)
        output.write(chunk)
    if received != pinned.size:
        raise DownloadError(f"{pinned.url} is smaller than its pinned {pinned.size} bytes")
    return digest.hexdigest()


def download(
    pinned: PinnedFile,
    destination: Path,
    opener: Opener = open_url,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Fetches into a temporary sibling and renames only a file with the pinned SHA-256."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".download-")
    try:
        with os.fdopen(descriptor, "wb") as output, opener(pinned.url, SOCKET_TIMEOUT) as response:
            digest = _copy(response, output, pinned, clock)
        if digest != pinned.sha256:
            raise DownloadError(f"{pinned.url} does not match its pinned SHA-256; it was deleted")
        os.replace(temporary, destination)
    except (OSError, HTTPException) as error:
        raise DownloadError(f"Could not download {pinned.url}: {error}") from error
    finally:
        Path(temporary).unlink(missing_ok=True)
