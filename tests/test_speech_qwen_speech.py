import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import allure
import pytest

from lexiflux.speech import qwen_speech
from lexiflux.speech.bounded_process import OutputLimitError, ProcessResult
from lexiflux.speech.qwen_speech import QwenSpeech, delivery_instruction, token_budget
from lexiflux.speech.reference_wav import pcm_wav
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

RELEASE = "How are things shaping up for the release?"
DEADLINE = "I don't think we'll meet the deadline with this approach."
PCM = b"\x01\x00" * 24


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
                RELEASE, executable=tmp_path / "python", model=tmp_path / "model"
            )
        )
