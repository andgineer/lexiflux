"""Opt-in smoke of the real speech runtimes: LEXIFLUX_REAL_TTS=1 python -m pytest -m real_tts tests

On the owner's Mac, point LEXIFLUX_SPEECH_CACHE / LEXIFLUX_SPEECH_DATA at phrase-gym's folders so
its installed runtimes, voices and Qwen model are used and nothing is downloaded.
"""

import io
import os
import wave
from pathlib import Path

import allure
import pytest

from lexiflux.speech import worker
from lexiflux.speech.qwen_runtime import supports_qwen
from lexiflux.speech.speech_routing import SpeechRouter, configured_speech
from tests.speech_fakes import run_async

pytestmark = [
    pytest.mark.real_tts,
    pytest.mark.skipif(
        os.environ.get("LEXIFLUX_REAL_TTS") != "1",
        reason="set LEXIFLUX_REAL_TTS=1 to run the real speech runtimes",
    ),
    allure.epic("Instant Anki"),
    allure.feature("Pronunciation"),
]

ONNXRUNTIME_HOME = Path.home() / "Library/Application Support/Microsoft/DeveloperTools/.onnxruntime"


def sample_rate(audio: bytes) -> int:
    with wave.open(io.BytesIO(audio)) as wav:
        assert wav.getnframes() > 0
        return wav.getframerate()


def onnxruntime_state() -> dict[str, int] | None:
    # Piper runs without HOME, so only the real home folder shows whether onnxruntime wrote there.
    if not ONNXRUNTIME_HOME.exists():
        return None
    return {path.name: path.stat().st_mtime_ns for path in ONNXRUNTIME_HOME.iterdir()}


@pytest.mark.parametrize(("language", "word"), [("en", "hand"), ("de", "Hand"), ("sr", "рука")])
def test_piper_speaks_a_word(language, word):
    before = onnxruntime_state()
    router = configured_speech()
    piper_only = SpeechRouter(router.piper)

    audio = run_async(worker.record(piper_only, language, word))

    assert audio.startswith(b"RIFF")
    assert sample_rate(audio) == 22_050
    assert onnxruntime_state() == before


@pytest.mark.skipif(not supports_qwen(), reason="Qwen needs an Apple silicon Mac with macOS 14+")
def test_qwen_speaks_an_english_word():
    router = configured_speech()
    assert router.qwen is not None

    async def speak() -> bytes:
        voice = await router.qwen.provide_voice("en")
        return await voice("hand")

    audio = run_async(speak())

    assert sample_rate(audio) == 24_000
