"""Opt-in smoke of the real speech runtimes: LEXIFLUX_REAL_TTS=1 python -m pytest -m real_tts tests

On a Mac, phrase-gym's installed runtimes, voices and models are used; what it does not have is
downloaded into the test's temporary folder.
"""

import io
import os
import wave
from pathlib import Path

import allure
import pytest

from lexiflux.speech import worker
from lexiflux.speech.speech_platform import supports_native_speech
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


@pytest.mark.skipif(
    not supports_native_speech(), reason="Qwen needs an Apple silicon Mac with macOS 14+"
)
@pytest.mark.parametrize(
    ("language", "word"),
    [
        ("en", "hand"),
        ("de", "Hand"),
        ("es", "mano"),
        ("fr", "main"),
        ("it", "mano"),
        ("ko", "손"),
        ("pt", "mão"),
        ("ru", "рука"),
        ("zh-CN", "手"),
    ],
)
def test_qwen_speaks_a_word(language, word):
    router = configured_speech()
    assert router.qwen is not None

    async def speak() -> bytes:
        voice = await router.qwen.provide_voice(language)
        return await voice(word)

    audio = run_async(speak())

    assert sample_rate(audio) == 24_000


@pytest.mark.skipif(
    not supports_native_speech(), reason="StyleTTS2 needs an Apple silicon Mac with macOS 14+"
)
@pytest.mark.parametrize("phrase", ["vidimo se sutra", "рука"])
def test_styletts_speaks_serbian(phrase):
    router = configured_speech()
    assert router.serbian is not None

    async def speak() -> bytes:
        voice = await router.serbian.provide_voice("sr")
        return await voice(phrase)

    assert sample_rate(run_async(speak())) == 24_000
