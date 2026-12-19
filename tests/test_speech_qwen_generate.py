import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import allure
import pytest

from lexiflux.speech.qwen_speech import SCRIPT

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

TEXT = "I don't think we'll meet the deadline with this approach."
INSTRUCTION = "Flag a realistic concern to a colleague in a calm, tactful way."
PCM = b"\x01\x00" * 16


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch):
    samples = MagicMock(ndim=1, size=16)
    numpy = Mock(asarray=Mock(return_value=samples))
    numpy.clip.return_value.astype.return_value.tobytes.return_value = PCM
    model = Mock()
    load = Mock(return_value=model)
    monkeypatch.setitem(sys.modules, "mlx_audio.tts.utils", SimpleNamespace(load_model=load))
    monkeypatch.setitem(sys.modules, "numpy", numpy)
    generate = runpy.run_path(str(SCRIPT))["generate"]
    return generate, model.generate_custom_voice, numpy


def result(tokens: int, sample_rate: int = 24_000):
    return [SimpleNamespace(audio="generated samples", sample_rate=sample_rate, token_count=tokens)]


def test_a_full_budget_triggers_one_retry_and_reuses_the_verbatim_text(
    runner, tmp_path: Path
) -> None:
    generate, synthesize, numpy = runner
    synthesize.side_effect = [result(65), result(28)]
    assert generate(tmp_path, TEXT, INSTRUCTION, 65, "english", "Aiden") == PCM
    kwargs = [call.kwargs for call in synthesize.call_args_list]
    assert kwargs == [
        dict(
            text=TEXT,
            speaker="Aiden",
            language="english",
            instruct=INSTRUCTION,
            temperature=0.55,
            max_tokens=65,
        ),
        dict(
            text=TEXT,
            speaker="Aiden",
            language="english",
            instruct=INSTRUCTION,
            temperature=0.55,
            max_tokens=130,
        ),
    ]
    numpy.asarray.assert_called_once_with("generated samples")
    numpy.clip.return_value.astype.assert_called_once_with("<i2")


def test_two_capped_takes_are_rejected(runner, tmp_path: Path) -> None:
    generate, synthesize, _ = runner
    synthesize.side_effect = [result(384), result(768)]
    with pytest.raises(RuntimeError, match="token limit twice"):
        generate(tmp_path, TEXT, INSTRUCTION, 384, "english", "Aiden")
    assert synthesize.call_count == 2


def test_qwen_refuses_a_result_at_the_wrong_sample_rate(runner, tmp_path: Path) -> None:
    generate, synthesize, _ = runner
    synthesize.return_value = result(20, 22_050)
    with pytest.raises(RuntimeError, match="invalid speech samples"):
        generate(tmp_path, TEXT, INSTRUCTION, 65, "english", "Aiden")


@pytest.mark.parametrize(
    "language,speaker", [("german", "Aiden"), ("korean", "Sohee"), ("chinese", "Vivian")]
)
def test_generate_forwards_the_language_and_the_speaker(
    runner, tmp_path: Path, language: str, speaker: str
) -> None:
    generate, synthesize, _ = runner
    synthesize.return_value = result(20)
    assert generate(tmp_path, TEXT, INSTRUCTION, 65, language, speaker) == PCM
    assert synthesize.call_args.kwargs["language"] == language
    assert synthesize.call_args.kwargs["speaker"] == speaker
