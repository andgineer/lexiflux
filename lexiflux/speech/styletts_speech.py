import json
import os
import tempfile
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from lexiflux.speech import paths
from lexiflux.speech.bounded_process import OutputLimitError, run_bounded
from lexiflux.speech.languages import LearningLanguage
from lexiflux.speech.reference_wav import (
    MAX_REFERENCE_BYTES,
    MIN_WAV_BYTES,
    pcm_wav,
    validate_wav,
)
from lexiflux.speech.speech_backend import Speak
from lexiflux.speech.styletts_model import StyleTTSModel
from lexiflux.speech.styletts_runtime import StyleTTSRuntime

SYNTHESIS_TIMEOUT = 180
MAX_STDERR_BYTES = 64 * 1024
SAMPLE_RATE = 24_000
SCRIPT = Path(__file__).with_name("styletts_generate.py")


@dataclass
class StyleTTSSpeech:
    runtime: StyleTTSRuntime = field(default_factory=StyleTTSRuntime)
    model: StyleTTSModel = field(default_factory=StyleTTSModel)

    async def provide_voice(self, language: LearningLanguage) -> Speak:
        if language != "sr":
            raise RuntimeError("StyleTTS2 is configured only for Serbian")
        executable = await self.runtime.provide()
        return partial(self.synthesize, executable=executable, model=self.model.provide())

    async def synthesize(self, text: str, *, executable: Path, model: Path) -> bytes:
        with tempfile.TemporaryDirectory(dir=paths.speech_temp_dir()) as directory:
            root = Path(directory)
            request = root / "input.json"
            request.write_text(
                json.dumps({"text": text}),
                encoding="utf-8",
            )
            try:
                output = await run_bounded(
                    executable,
                    ["-I", "-B", str(SCRIPT), str(model), str(request)],
                    cwd=root,
                    environment={
                        "PATH": os.defpath,
                        "HOME": str(root),
                        "TMPDIR": str(root),
                        "OMP_NUM_THREADS": "2",
                        "MKL_NUM_THREADS": "2",
                        "LANG": "C.UTF-8",
                        "HF_HUB_OFFLINE": "1",
                        "HF_HUB_DISABLE_TELEMETRY": "1",
                        "HF_HOME": str(root),
                    },
                    timeout=SYNTHESIS_TIMEOUT,
                    stdout_limit=MAX_REFERENCE_BYTES - MIN_WAV_BYTES,
                    stderr_limit=MAX_STDERR_BYTES,
                )
            except TimeoutError:
                raise RuntimeError("StyleTTS2 synthesis timed out") from None
            except OutputLimitError:
                raise RuntimeError("StyleTTS2 synthesis exceeded its output limit") from None
        if output.returncode:
            raise RuntimeError("StyleTTS2 could not synthesize a complete Serbian reference")
        audio = pcm_wav(output.stdout, SAMPLE_RATE)
        validate_wav(audio, SAMPLE_RATE)
        return audio
