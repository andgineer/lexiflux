import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import allure
import pytest

from lexiflux.speech import paths, speech_routing, styletts_speech
from lexiflux.speech.bounded_process import OutputLimitError, ProcessResult
from lexiflux.speech.reference_wav import pcm_wav
from lexiflux.speech.styletts_speech import StyleTTSSpeech
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]


@pytest.mark.parametrize("supported", [False, True])
def test_only_a_supported_mac_gets_the_local_models(monkeypatch, supported):
    monkeypatch.setattr(speech_routing, "supports_native_speech", lambda: supported)
    speech = speech_routing.configured_speech()
    assert (speech.serbian is not None) == supported
    assert (speech.qwen is not None) == supported


def test_the_serbian_model_refuses_another_language():
    with pytest.raises(RuntimeError, match="only for Serbian"):
        run_async(StyleTTSSpeech().provide_voice("hr"))


@pytest.mark.parametrize("failure", [None, "timeout", "limit", "process", "empty"])
def test_synthesis_uses_isolated_cpu_process_and_validates_audio(tmp_path, monkeypatch, failure):
    verified = []
    model = SimpleNamespace(provide=lambda: verified.append(True) or tmp_path)
    runtime = Mock(provide=AsyncMock(return_value=tmp_path / "python"))
    speech = StyleTTSSpeech(runtime, model)

    async def run(executable, args, **kwargs):
        assert executable == tmp_path / "python"
        assert args[:2] == ["-I", "-B"]
        assert json.loads(Path(args[-1]).read_text(encoding="utf-8")) == {"text": "видимо се сутра"}
        assert kwargs["cwd"] != tmp_path
        assert "SECRET" not in kwargs["environment"]
        assert kwargs["environment"]["HF_HUB_OFFLINE"] == "1"
        assert kwargs["timeout"] == 180
        assert verified and kwargs["cwd"].parent == paths.speech_temp_dir()
        assert kwargs["environment"]["TMPDIR"] == str(kwargs["cwd"])
        if failure == "timeout":
            raise TimeoutError
        if failure == "limit":
            raise OutputLimitError
        return ProcessResult(
            int(failure == "process"), b"" if failure == "empty" else b"\x01\x00" * 48, b""
        )

    monkeypatch.setenv("SECRET", "excluded")
    monkeypatch.setattr(styletts_speech, "run_bounded", run)
    speak = run_async(speech.provide_voice("sr"))
    result = speak("видимо се сутра")
    if failure:
        with pytest.raises((RuntimeError, ValueError)):
            run_async(result)
    else:
        assert run_async(result) == pcm_wav(b"\x01\x00" * 48, 24_000)
