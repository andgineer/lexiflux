import runpy
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import allure
import pytest

from lexiflux.speech.styletts_speech import SCRIPT

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]


@pytest.mark.parametrize("failure", ["", "rate", "nonfinite", "silent"])
def test_cpu_entry_point_uses_exact_preset_and_pcm_contract(monkeypatch, tmp_path, failure):
    request = tmp_path / "input.json"
    request.write_text('{"text":"vidimo se sutra"}', encoding="utf-8")
    samples = MagicMock(ndim=1)
    numpy = Mock()
    numpy.isfinite.return_value.all.return_value = failure != "nonfinite"
    pcm = numpy.clip.return_value.astype.return_value
    pcm.any.return_value = failure != "silent"
    pcm.tobytes.return_value = b"\x01\x00"
    model = Mock(sample_rate=22050 if failure == "rate" else 24000)
    model.synthesize.return_value.numpy.return_value = samples
    load = Mock(return_value=model)
    torch = Mock()
    output = Mock()
    monkeypatch.setitem(sys.modules, "numpy", numpy)
    monkeypatch.setitem(sys.modules, "torch", torch)
    loader = SimpleNamespace(get_data_path=lambda: str(tmp_path / "original-data"))
    monkeypatch.setitem(sys.modules, "espeakng_loader", loader)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "serbian_tts", SimpleNamespace(SerbianTTS=load))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), str(tmp_path), str(request)])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "stdout", output)
    main = runpy.run_path(str(SCRIPT))["main"]
    if failure:
        with pytest.raises(RuntimeError):
            main()
        output.buffer.write.assert_not_called()
    else:
        main()
        output.buffer.write.assert_called_once_with(b"\x01\x00")
    torch.set_num_threads.assert_called_once_with(2)
    torch.manual_seed.assert_called_once_with(42)
    load.assert_called_once_with(model_dir=str(tmp_path), device="cpu")
    model.synthesize.assert_called_once_with("vidimo se sutra", "businessman")
