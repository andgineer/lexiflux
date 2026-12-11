"""Fake voices, voice files and runtimes for the speech tests, after phrase-gym's fakes."""

import asyncio
import dataclasses
import hashlib
import json
import threading
from collections.abc import Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from lexiflux.speech import voice_provisioning
from lexiflux.speech.languages import LearningLanguage
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.reference_wav import pcm_wav
from lexiflux.speech.speech_backend import Speak
from lexiflux.speech.voice_download import DownloadError, PinnedFile
from lexiflux.speech.voice_provisioning import PinnedVoice
from tests.executables import python_program

QWEN_AUDIO = pcm_wav(b"\x01\x00" * 48, 24_000)
PIPER_AUDIO = pcm_wav(b"\x02\x00" * 48, 22_050)
# The real pins, before a test replaces them with small voices.
REAL_PINS = dict(voice_provisioning.PINNED_VOICES)


@dataclass
class FakeVoice:
    name: str
    calls: list[tuple[str, str]]
    audio: bytes = PIPER_AUDIO
    failure: str = ""
    # How many times the failure happens; None: every time.
    failures: int | None = None
    # A synchronous wait inside setup, like phrase-gym's blocking downloads and hashing.
    setup_gate: threading.Event | None = None
    speak_gate: threading.Event | None = None
    texts: dict[str, bytes] = field(default_factory=dict)

    def _failing(self) -> bool:
        if self.failures is None:
            return True
        if self.failures > 0:
            self.failures -= 1
            return True
        return False

    async def provide_voice(self, language: LearningLanguage) -> Speak:
        self.calls.append((f"{self.name} setup", language))
        if self.setup_gate is not None:
            assert self.setup_gate.wait(30), "the test never released the setup"
        if self.failure == "setup" and self._failing():
            raise RuntimeError(f"{self.name} setup failed")

        async def speak(text: str) -> bytes:
            self.calls.append((self.name, text))
            if self.speak_gate is not None:
                assert self.speak_gate.wait(30), "the test never released the synthesis"
            if self.failure == "synthesis" and self._failing():
                raise RuntimeError(f"{self.name} synthesis failed")
            if self.failure == "truncated" and self._failing():
                return self.audio[:-4]
            return self.texts.get(text, self.audio)

        return speak


PIPER_PROGRAM = """import sys
if '-c' in sys.argv:
    print('1.8.0')
else:
    sys.stdout.buffer.write(b'\\x01\\x00' * 100)
"""
LOCALES = {"en": "en_US", "de": "de_DE"}


def piper_program(path: Path) -> Path:
    """A stand-in for a Piper runtime's Python: answers the version check and speaks PCM."""
    return python_program(path, PIPER_PROGRAM)


def small_voice(language: str) -> tuple[PinnedVoice, dict[str, bytes]]:
    """A pinned voice of the real name and folder whose files are a few bytes."""
    real = REAL_PINS[language]
    model = f"{language} model".encode()
    config = json.dumps(
        {"language": {"code": LOCALES[language]}, "audio": {"sample_rate": 22_050}},
    ).encode()
    pinned = dataclasses.replace(
        real,
        model_sha256=hashlib.sha256(model).hexdigest(),
        model_size=len(model),
        config_sha256=hashlib.sha256(config).hexdigest(),
        config_size=len(config),
    )
    return pinned, {f"{real.name}.onnx": model, f"{real.name}.onnx.json": config}


def small_pins(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """Pin English and German to small voices; returns every voice file's content by name."""
    content: dict[str, bytes] = {}
    for language in REAL_PINS:
        pinned, files = small_voice(language)
        monkeypatch.setitem(voice_provisioning.PINNED_VOICES, language, pinned)
        content.update(files)
    return content


def put_voices(cache: Path, content: dict[str, bytes], languages: tuple[str, ...]) -> None:
    """Lay out voices the way phrase-gym's cache folder holds them."""
    for language in languages:
        pinned = voice_provisioning.PINNED_VOICES[language]
        for _file, path in pinned.files(cache / "voices"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content[path.name])


class FakeSources:
    """A downloader serving the small voices; counts what it fetched."""

    def __init__(self, content: dict[str, bytes], failures: int = 0) -> None:
        self.content = content
        self.fetched: list[Path] = []
        self.failures = failures

    def __call__(self, pinned: PinnedFile, destination: Path) -> None:
        self.fetched.append(destination)
        if self.failures:
            self.failures -= 1
            raise DownloadError(f"Could not download {pinned.url}: timed out")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.content[destination.name])


class FakeInstaller:
    """Installs a Piper runtime that is the fake Piper program."""

    def __init__(self) -> None:
        self.targets: list[Path] = []

    async def __call__(self, target: Path) -> Path:
        self.targets.append(target)
        return piper_program(runtime_python(target))


def snapshot(root: Path) -> dict[str, tuple[int, int, bytes]]:
    """Every path under root with its mode, modification time and content."""
    result = {}
    for path in sorted(root.rglob("*")):
        stat = path.lstat()
        content = path.read_bytes() if path.is_file() else b""
        result[str(path.relative_to(root))] = (stat.st_mode, stat.st_mtime_ns, content)
    return result


def run_async[T](coro: Coroutine[Any, Any, T]) -> T:
    """asyncio.run on its own thread: Playwright keeps a loop running on the main thread."""
    result: list[T] = []
    failure: list[BaseException] = []

    def run() -> None:
        try:
            result.append(asyncio.run(coro))
        except BaseException as exc:  # noqa: BLE001 - re-raised on the test's thread.
            failure.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    if failure:
        raise failure[0]
    return result[0]
