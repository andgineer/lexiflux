import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import allure
import pytest

from lexiflux.speech import qwen_speech
from lexiflux.speech.bounded_process import OutputLimitError, ProcessResult
from lexiflux.speech.languages import LEARNING_LANGUAGES
from lexiflux.speech.qwen_profiles import PROFILES, delivery_instruction
from lexiflux.speech.qwen_speech import QwenSpeech, token_budget
from lexiflux.speech.reference_wav import pcm_wav
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

RELEASE = "How are things shaping up for the release?"
DEADLINE = "I don't think we'll meet the deadline with this approach."
PCM = b"\x01\x00" * 24
VOICES = {
    "en": ("english", "Aiden"),
    "de": ("german", "Aiden"),
    "es": ("spanish", "Aiden"),
    "fr": ("french", "Aiden"),
    "it": ("italian", "Aiden"),
    "ko": ("korean", "Sohee"),
    "pt": ("portuguese", "Aiden"),
    "ru": ("russian", "Aiden"),
    "zh-CN": ("chinese", "Vivian"),
}


def test_short_audition_budgets_and_long_budget_bound() -> None:
    assert token_budget(RELEASE) == token_budget(DEADLINE) == 65
    assert 65 < token_budget("a longer input " * 9) < token_budget("word " * 150) == 384
    assert "genuine interest" in delivery_instruction(RELEASE)
    assert "calm, tactful way" in delivery_instruction(DEADLINE)
    assert "casual conversation speed" in delivery_instruction("See you tomorrow.")


def test_qwen_sends_verbatim_text_with_a_separate_delivery_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "venv/bin/python"
    model = tmp_path / "weights"
    voice = QwenSpeech(
        Mock(provide=AsyncMock(return_value=executable)), Mock(provide=Mock(return_value=model))
    )
    text = 'Could you say "café" again?'

    async def launch(program, args, *, cwd, environment, timeout, stdout_limit, stderr_limit):
        assert program == executable and args[:3] == ["-I", str(qwen_speech.SCRIPT), str(model)]
        file = Path(args[3])
        assert file.parent == cwd
        supplied = json.loads(file.read_text(encoding="utf-8"))
        assert supplied["text"] == text and "genuine interest" in supplied["instruction"]
        assert supplied["budget"] == 65 and environment["HF_HUB_OFFLINE"] == "1"
        assert timeout == 180 and stdout_limit == (8 << 20) - 44 and stderr_limit == 64 << 10
        return ProcessResult(0, PCM, b"MLX log")

    monkeypatch.setattr(qwen_speech, "run_bounded", launch)
    speak = run_async(voice.provide_voice("en"))
    assert run_async(speak(text)) == pcm_wav(PCM, 24_000)


@pytest.mark.parametrize(
    ("result", "error", "message"),
    [
        (ProcessResult(0, b"", b""), ValueError, "size is invalid"),
        (ProcessResult(0, PCM[:-1], b""), ValueError, "audio is incomplete"),
        (ProcessResult(1, PCM, b""), RuntimeError, "could not synthesize"),
        (TimeoutError(), RuntimeError, "timed out"),
        (OutputLimitError(), RuntimeError, "output limit"),
    ],
)
def test_qwen_rejects_failed_or_incomplete_child_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: ProcessResult | Exception,
    error: type[Exception],
    message: str,
) -> None:
    launch = (
        AsyncMock(side_effect=result)
        if isinstance(result, Exception)
        else AsyncMock(return_value=result)
    )
    monkeypatch.setattr(qwen_speech, "run_bounded", launch)
    with pytest.raises(error, match=message):
        run_async(
            QwenSpeech().synthesize(
                RELEASE,
                executable=tmp_path / "python",
                model=tmp_path / "model",
                language="en",
            )
        )


def test_qwen_voices_are_lexiflux_languages_with_a_piper_fallback() -> None:
    assert set(PROFILES) == set(VOICES) <= set(LEARNING_LANGUAGES)


@pytest.mark.parametrize("language", VOICES)
def test_each_language_and_speaker_reaches_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    async def launch(_program, args, **_kwargs):
        supplied = json.loads(Path(args[-1]).read_text(encoding="utf-8"))
        assert (supplied["language"], supplied["speaker"]) == VOICES[language]
        assert supplied["instruction"] == delivery_instruction("verbatim text?", language)
        assert ("American English" in supplied["instruction"]) == (language == "en")
        return ProcessResult(0, PCM, b"")

    monkeypatch.setattr(qwen_speech, "run_bounded", launch)
    voice = QwenSpeech(
        Mock(provide=AsyncMock(return_value=tmp_path / "python")),
        Mock(provide=Mock(return_value=tmp_path)),
    )
    speak = run_async(voice.provide_voice(language))
    assert run_async(speak("verbatim text?")) == pcm_wav(PCM, 24_000)


def test_qwen_refuses_a_language_it_has_no_voice_for() -> None:
    with pytest.raises(RuntimeError, match="no voice for sr"):
        run_async(QwenSpeech().provide_voice("sr"))
