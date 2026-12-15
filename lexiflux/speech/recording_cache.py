"""Throwaway recordings, one WAV per (language, looked-up text), shared by every reader."""

import hashlib
import logging
import os
import threading
from contextlib import suppress
from pathlib import Path

from lexiflux.anki.store import nfc
from lexiflux.speech import paths

logger = logging.getLogger(__name__)


def recordings_dir() -> Path:
    return paths.SPEECH_HOME / "recordings"


def cache_path(language: str, term: str) -> Path:
    digest = hashlib.sha256(nfc(term).encode()).hexdigest()
    return recordings_dir() / language / f"{digest}.wav"


def read(language: str, term: str) -> bytes | None:
    try:
        return cache_path(language, term).read_bytes()
    except OSError:
        return None


def write(language: str, term: str, audio: bytes) -> None:
    path = cache_path(language, term)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(audio)
        os.replace(temporary, path)
    except OSError as exc:
        logger.warning("could not cache the recording of %r: %s", term, exc)
        with suppress(OSError):
            temporary.unlink(missing_ok=True)
