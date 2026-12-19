"""One speech worker per process: records looked-up words one at a time, off the card path."""

import asyncio
import logging
import platform
import sys
import threading
import time
from collections import deque
from collections.abc import Callable

from lexiflux.anki import loop, registry
from lexiflux.anki.store import WordKey
from lexiflux.speech import recording_cache
from lexiflux.speech.speech_platform import MIN_MACOS_MAJOR
from lexiflux.speech.speech_routing import EXPECTED_FAILURES, SpeechRouter, configured_speech
from lexiflux.speech.voice_provisioning import PINNED_VOICES

logger = logging.getLogger(__name__)

HAND_OFF_TIMEOUT_SECONDS = 600.0
PLAY_WAIT_SECONDS = 60.0

Job = tuple[str, str, str]

# Each job asks for its router anew, so a failed setup or a removed shared file is resolved again.
router_factory: Callable[[], SpeechRouter] = configured_speech


def supported_platform() -> bool:
    """A platform phrase-gym's pinned onnxruntime wheels for CPython 3.13 cover."""
    return platform_supported(
        sys.platform,
        platform.machine(),
        platform.mac_ver()[0],
        platform.libc_ver()[0],
    )


def platform_supported(system: str, machine: str, macos: str, libc: str) -> bool:
    machine = machine.lower()
    if system == "darwin":
        major = macos.partition(".")[0]
        return machine == "arm64" and major.isdecimal() and int(major) >= MIN_MACOS_MAJOR
    if system == "linux":
        return libc == "glibc" and machine in {"x86_64", "aarch64"}
    if system == "win32":
        return machine == "amd64"
    return False


def has_voice(language: str) -> bool:
    return language in PINNED_VOICES and supported_platform()


async def record(speech: SpeechRouter, language: str, text: str) -> bytes:
    speak = await speech.provide_voice(language, "auto")
    return await speak(text)


async def _hand_off(account: str, key: WordKey, audio: bytes) -> None:
    store = await registry.open_store(account)
    if store is None:
        # Never opens a store, so a disconnect or switch is not undone; the pass queues it again.
        logger.info("no open Anki collection for %r; its recording is discarded", key.term)
        return
    await store.add_recording(key, audio)


class SpeechWorker:
    def __init__(self) -> None:
        self._jobs: deque[Job] = deque()
        self._keys: set[Job] = set()
        self._idle = threading.Condition()
        self._thread: threading.Thread | None = None

    def queue(self, account: str, key: WordKey) -> None:
        """Queue a word's recording unless the same word is already queued or running."""
        self._add((account, key.language, key.term), first=False)

    def queue_first(self, job: Job) -> None:
        self._add(job, first=True)

    def speak_now(self, language: str, term: str, timeout: float) -> bytes | None:
        """None if not ready in time."""
        audio = recording_cache.read(language, term)
        if audio is not None:
            return audio
        job = ("", language, term)
        self.queue_first(job)
        deadline = time.monotonic() + timeout
        with self._idle:
            while job in self._keys:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._idle.wait(remaining)
        return recording_cache.read(language, term)

    def _add(self, job: Job, *, first: bool) -> None:
        if not has_voice(job[1]):
            return
        with self._idle:
            if job in self._keys:
                return
            self._keys.add(job)
            if first:
                self._jobs.appendleft(job)
            else:
                self._jobs.append(job)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run,
                    name="lexiflux-speech",
                    daemon=True,
                )
                self._thread.start()
            self._idle.notify_all()

    def drain(self, timeout: float) -> bool:
        """Wait until no job is queued or running; False on timeout."""
        deadline = time.monotonic() + timeout
        with self._idle:
            while self._keys:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(remaining)
        return True

    def clear(self) -> None:
        with self._idle:
            self._keys.clear()
            self._jobs.clear()
            self._idle.notify_all()

    def _run(self) -> None:
        while True:
            with self._idle:
                while not self._jobs:
                    self._idle.wait()
                job = self._jobs.popleft()
            try:
                self._process(job)
            except EXPECTED_FAILURES as exc:
                logger.warning("could not record %r: %s", job[2], exc)
            except Exception:
                # Any failure, a database error in the hand-off included, must not end the worker.
                logger.exception("could not record %r", job[2])
            finally:
                with self._idle:
                    self._keys.discard(job)
                    self._idle.notify_all()

    def _process(self, job: Job) -> None:
        account, language, term = job
        audio = recording_cache.read(language, term)
        if audio is None:
            audio = asyncio.run(record(router_factory(), language, term))
            recording_cache.write(language, term, audio)
        if account:
            loop.run(_hand_off(account, WordKey(language, term), audio), HAND_OFF_TIMEOUT_SECONDS)


WORKER = SpeechWorker()


class Recorder:
    """The speech side of one AnkiWeb account's store."""

    def __init__(self, account: str) -> None:
        self.account = account

    def wanted(self, language: str) -> bool:
        return has_voice(language)

    def queue(self, key: WordKey) -> None:
        WORKER.queue(self.account, key)
