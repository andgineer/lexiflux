import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

import allure
import pytest

import lexiflux.speech.piper_speech as speech_module
from lexiflux.speech.bounded_process import run_bounded
from lexiflux.speech.piper_speech import PiperSpeech
from lexiflux.speech.speech_backend import MissingVoiceError
from lexiflux.speech.languages import LearningLanguage
from tests.executables import process_running, python_program
from tests.fake_piper import voice_setup
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]


# The runtime identity check gets min(max(timeout, 1), 10) seconds, so a generous timeout keeps
# a slow Python child start under load from failing tests that are not about timeouts.
def synthesize(path: Path, timeout: float = 30, language: LearningLanguage = "en") -> bytes:
    speech = PiperSpeech(path, timeout=timeout)
    return run_async(speech.synthesize("A complete phrase.", language))


def test_verified_runtime_produces_bounded_wav(tmp_path: Path) -> None:
    result = synthesize(voice_setup(tmp_path))
    assert result.startswith(b"RIFF")
    assert len(result) == 244


def test_each_learning_language_speaks_with_its_own_voice(tmp_path: Path) -> None:
    voice_path = voice_setup(tmp_path, languages=("en", "de"))
    assert synthesize(voice_path, language="de").startswith(b"RIFF")
    assert synthesize(voice_path, language="en").startswith(b"RIFF")
    PiperSpeech(voice_path).check_voice("de")


def test_a_missing_voice_is_named_while_the_other_language_keeps_working(tmp_path: Path) -> None:
    voice_path = voice_setup(tmp_path, languages=("en",))
    with pytest.raises(MissingVoiceError, match="de-DE"):
        PiperSpeech(voice_path).check_voice("de")
    with pytest.raises(MissingVoiceError):
        synthesize(voice_path, language="de")
    assert synthesize(voice_path, language="en").startswith(b"RIFF")
    fake = PiperSpeech(None, fake=True, fake_voices=("en",))
    with pytest.raises(MissingVoiceError):
        fake.check_voice("de")
    fake.check_voice("en")


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("stderr", "Piper failed"),
        ("empty", "no audio"),
        ("timeout", "timed out"),
    ],
)
def test_child_failures_are_actionable(tmp_path: Path, mode: str, message: str) -> None:
    with pytest.raises(RuntimeError, match=message):
        synthesize(voice_setup(tmp_path, mode), timeout=3 if mode == "timeout" else 30)


@pytest.mark.parametrize(
    ("mode", "limit_name"),
    [("large", "MAX_REFERENCE_BYTES"), ("large-stderr", "MAX_STDERR_BYTES")],
)
def test_output_limits_terminate_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, limit_name: str
) -> None:
    monkeypatch.setattr(speech_module, limit_name, 128)
    with pytest.raises(RuntimeError, match="bounded output"):
        synthesize(voice_setup(tmp_path, mode))


def test_runtime_version_must_match_configuration(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="version does not match"):
        synthesize(voice_setup(tmp_path, version="9.9.9"))


def test_hash_locale_and_malformed_configuration_fail_before_synthesis(tmp_path: Path) -> None:
    voice_path = voice_setup(tmp_path)
    voice = json.loads(voice_path.read_text(encoding="utf-8"))
    voice["voices"]["en"]["model_sha256"] = "0" * 64
    voice_path.write_text(json.dumps(voice), encoding="utf-8")
    with pytest.raises(RuntimeError, match="checksum"):
        synthesize(voice_path)

    voice_path = voice_setup(tmp_path)
    config = Path(json.loads(voice_path.read_text(encoding="utf-8"))["voices"]["en"]["config"])
    settings = json.loads(config.read_text(encoding="utf-8"))
    settings["language"]["code"] = "de_DE"
    config.write_text(json.dumps(settings), encoding="utf-8")
    voice = json.loads(voice_path.read_text(encoding="utf-8"))
    voice["voices"]["en"]["config_sha256"] = hashlib.sha256(config.read_bytes()).hexdigest()
    voice_path.write_text(json.dumps(voice), encoding="utf-8")
    with pytest.raises(RuntimeError, match="must be en-US"):
        synthesize(voice_path)

    voice["voices"] = {"en": {"model": "only a model"}}
    voice_path.write_text(json.dumps(voice), encoding="utf-8")
    with pytest.raises(RuntimeError, match="malformed"):
        synthesize(voice_path)

    voice_path.write_text("not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="malformed"):
        synthesize(voice_path)


def test_cancellation_kills_and_reaps_stubborn_child(tmp_path: Path) -> None:
    executable = python_program(
        tmp_path / "stubborn-child",
        """import pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pending = pathlib.Path(sys.argv[1] + '.pending')
pending.write_text(str(__import__('os').getpid()), encoding="utf-8")
pending.replace(sys.argv[1])
time.sleep(30)
""",
    )
    pid_path = tmp_path / "child.pid"

    async def scenario() -> int:
        task = asyncio.create_task(
            run_bounded(
                executable,
                [str(pid_path)],
                cwd=tmp_path,
                environment={"PATH": str(tmp_path), "LANG": "C.UTF-8"},
                timeout=60,
                stdout_limit=1_024,
                stderr_limit=1_024,
            )
        )
        # Child start-up is not under test; the pid file appears whole once the child runs.
        deadline = time.monotonic() + 30
        while not pid_path.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert pid_path.exists()
        pid = int(pid_path.read_text(encoding="utf-8"))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return pid

    pid = run_async(scenario())
    assert not process_running(pid)


def test_a_german_voice_must_speak_german(tmp_path: Path) -> None:
    voice_path = voice_setup(tmp_path, languages=("en", "de"))
    voice = json.loads(voice_path.read_text(encoding="utf-8"))
    voice["voices"]["de"] = voice["voices"]["en"]
    voice_path.write_text(json.dumps(voice), encoding="utf-8")
    with pytest.raises(RuntimeError, match="must be de-DE"):
        synthesize(voice_path, language="de")


def test_an_old_single_voice_file_names_the_move(tmp_path: Path) -> None:
    voice_path = voice_setup(tmp_path)
    voice = json.loads(voice_path.read_text(encoding="utf-8"))
    voice_path.write_text(json.dumps({**voice.pop("voices")["en"], **voice}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="old single-voice format; move its voice fields"):
        PiperSpeech(voice_path).check_voice("en")


def test_a_missing_voice_file_is_named(tmp_path: Path) -> None:
    missing = tmp_path / "absent.json"
    with pytest.raises(RuntimeError, match=re.escape(f"voice file {missing} does not exist")):
        PiperSpeech(missing).check_voice("en")
