import hashlib
import io
import itertools
import urllib.error
import urllib.request
from http.client import HTTPMessage
from pathlib import Path

import allure
import pytest

from lexiflux.speech import voice_download
from lexiflux.speech.voice_download import (
    DownloadError,
    HttpsRedirects,
    PinnedFile,
    download,
    open_url,
)

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

CONTENT = b"voice model bytes"
PINNED = PinnedFile("https://example.test/voice.onnx", hashlib.sha256(CONTENT).hexdigest(), 17)


def serving(content: bytes):  # noqa: ANN201 - a fake opener
    def opener(url: str, timeout: float) -> io.BufferedIOBase:
        assert (url, timeout) == (PINNED.url, voice_download.SOCKET_TIMEOUT)
        return io.BytesIO(content)

    return opener


def leftovers(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def test_a_verified_download_is_renamed_into_place(tmp_path: Path) -> None:
    destination = tmp_path / "voices" / "voice.onnx"
    download(PINNED, destination, serving(CONTENT))
    assert destination.read_bytes() == CONTENT
    assert leftovers(destination.parent) == ["voice.onnx"]


def test_a_hash_mismatch_is_deleted_and_reported(tmp_path: Path) -> None:
    destination = tmp_path / "voice.onnx"
    with pytest.raises(DownloadError, match="does not match its pinned SHA-256; it was deleted"):
        download(PINNED, destination, serving(b"tampered voice bytes"[:17]))
    assert leftovers(tmp_path) == []


def test_an_oversized_download_stops_at_the_pinned_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_download, "CHUNK_BYTES", 4)
    with pytest.raises(DownloadError, match="larger than its pinned 17 bytes"):
        download(PINNED, tmp_path / "voice.onnx", serving(CONTENT + b"x" * 1_000))
    assert leftovers(tmp_path) == []


def test_a_truncated_download_is_deleted(tmp_path: Path) -> None:
    with pytest.raises(DownloadError, match="smaller than its pinned 17 bytes"):
        download(PINNED, tmp_path / "voice.onnx", serving(CONTENT[:-1]))
    assert leftovers(tmp_path) == []


def test_a_download_past_its_deadline_is_abandoned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_download, "CHUNK_BYTES", 4)
    ticks = itertools.count(0, voice_download.DEADLINE_SECONDS / 2)
    with pytest.raises(DownloadError, match="took longer than 600 s"):
        download(PINNED, tmp_path / "voice.onnx", serving(CONTENT), clock=lambda: next(ticks))
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize(
    "failure",
    [TimeoutError("timed out"), urllib.error.URLError("no route to host")],
)
def test_a_stalled_or_unreachable_source_is_a_download_error(
    tmp_path: Path, failure: OSError
) -> None:
    def opener(_url: str, _timeout: float) -> io.BufferedIOBase:
        raise failure

    with pytest.raises(DownloadError, match="Could not download https://example.test/voice.onnx"):
        download(PINNED, tmp_path / "voice.onnx", opener)
    assert leftovers(tmp_path) == []


def test_only_https_sources_are_opened() -> None:
    with pytest.raises(DownloadError, match="non-HTTPS"):
        open_url("http://example.test/voice.onnx", 1)


class Trickle(io.BufferedIOBase):
    """Sends one byte per network read and never fills a whole chunk."""

    def read(self, size: int | None = -1) -> bytes:
        raise AssertionError("a blocking read would wait for the whole chunk")

    def read1(self, size: int = -1) -> bytes:
        return b"v"


def test_a_trickling_source_is_abandoned_at_the_deadline(tmp_path: Path) -> None:
    ticks = itertools.count(0, 60)

    def opener(_url: str, _timeout: float) -> io.BufferedIOBase:
        return Trickle()

    with pytest.raises(DownloadError, match="took longer than 600 s"):
        download(PINNED, tmp_path / "voice.onnx", opener, clock=lambda: next(ticks))
    assert leftovers(tmp_path) == []


def test_a_redirect_away_from_https_is_refused() -> None:
    handler = HttpsRedirects()
    request = urllib.request.Request(PINNED.url)
    with pytest.raises(DownloadError, match="non-HTTPS redirect to http://cdn.example.test/v"):
        handler.redirect_request(
            request, None, 302, "Found", HTTPMessage(), "http://cdn.example.test/v"
        )
    followed = handler.redirect_request(
        request, None, 302, "Found", HTTPMessage(), "https://cdn.example.test/v"
    )
    assert followed is not None
    assert followed.full_url == "https://cdn.example.test/v"
