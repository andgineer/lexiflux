"""phrase-gym's router behaviour (tests/test_coach_speech_routing.py) against lexiflux's worker."""

from pathlib import Path

import allure
import pytest

from lexiflux.speech import qwen_runtime, worker
from lexiflux.speech.bounded_process import OutputLimitError, ProcessResult
from lexiflux.speech.qwen_runtime import QwenRuntime
from lexiflux.speech.qwen_speech import QwenSpeech
from lexiflux.speech.speech_routing import SpeechRouter
from tests.speech_fakes import PIPER_AUDIO, QWEN_AUDIO, FakeVoice
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]


def record(speech: SpeechRouter, language: str, text: str) -> bytes:
    return run_async(worker.record(speech, language, text))


@pytest.mark.parametrize(
    ("language", "supported_host", "chosen"),
    [
        ("en", True, "Qwen"),
        ("en", False, "Piper"),
        ("de", True, "Qwen"),
        ("de", False, "Piper"),
        ("zh-CN", True, "Qwen"),
        ("sr", True, "StyleTTS2"),
        ("sr", False, "Piper"),
        ("uk", True, "Piper"),
    ],
)
def test_the_router_picks_one_voice_and_sets_it_up_once(
    language: str, supported_host: bool, chosen: str
) -> None:
    calls: list[tuple[str, str]] = []
    piper = FakeVoice("Piper", calls)
    qwen = FakeVoice("Qwen", calls, QWEN_AUDIO) if supported_host else None
    serbian = FakeVoice("StyleTTS2", calls, QWEN_AUDIO) if supported_host else None

    audio = record(SpeechRouter(piper, qwen, serbian), language, "Hand")

    assert calls == [(f"{chosen} setup", language), (chosen, "Hand")]
    assert audio == (PIPER_AUDIO if chosen == "Piper" else QWEN_AUDIO)


@pytest.mark.parametrize("language", ["en", "de", "sr"])
@pytest.mark.parametrize("failure", ["setup", "synthesis", "truncated"])
def test_a_local_model_failure_falls_back_to_piper(
    capsys: pytest.CaptureFixture[str], failure: str, language: str
) -> None:
    calls: list[tuple[str, str]] = []
    name = "StyleTTS2" if language == "sr" else "Qwen"
    voice = FakeVoice(name, calls, QWEN_AUDIO, failure)
    speech = SpeechRouter(FakeVoice("Piper", calls), voice, voice)

    assert record(speech, language, "sign off") == PIPER_AUDIO

    assert calls[-1] == ("Piper", "sign off")
    assert calls.count(("Piper setup", language)) == 1
    step = "setup" if failure == "setup" else "synthesis"
    assert f"using Piper after {name} {step}" in capsys.readouterr().err


@pytest.mark.parametrize("failure", ["setup", "synthesis"])
def test_unavailable_speech_fails_the_job_and_a_retry_records(failure: str) -> None:
    calls: list[tuple[str, str]] = []
    piper = FakeVoice("Piper", calls, failure=failure, failures=1)
    speech = SpeechRouter(piper, FakeVoice("Qwen", calls, QWEN_AUDIO, failure))

    with pytest.raises(RuntimeError, match=f"Piper {failure} failed"):
        record(speech, "en", "sign off")
    assert record(speech, "en", "sign off") == PIPER_AUDIO


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (TimeoutError(), "Qwen runtime installation timed out"),
        (OutputLimitError(), "Qwen runtime installation exceeded its diagnostic output limit"),
        (PermissionError("permission denied"), "Qwen could not run its runtime installer"),
    ],
)
def test_a_qwen_installer_failure_falls_back_and_a_retry_installs_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: OSError | OutputLimitError,
    reason: str,
) -> None:
    manifest = tmp_path / "runtime.json"
    manifest.write_text("{}", encoding="utf-8")
    runtime = QwenRuntime(tmp_path / "runtime", manifest)
    attempts = []

    async def fail_install(
        _program: Path,
        args: list[str],
        _cwd: Path,
        _timeout: float,
    ) -> ProcessResult:
        attempts.append(args)
        raise failure

    monkeypatch.setattr(qwen_runtime, "_run", fail_install)
    calls: list[tuple[str, str]] = []
    speech = SpeechRouter(FakeVoice("Piper", calls), QwenSpeech(runtime=runtime))

    assert record(speech, "en", "sign off") == PIPER_AUDIO
    assert reason in capsys.readouterr().err
    assert len(attempts) == 1
    assert not runtime.directory.exists()

    assert record(speech, "en", "sign off") == PIPER_AUDIO
    assert len(attempts) == 2
