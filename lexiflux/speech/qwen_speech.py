import json
import os
import tempfile
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from lexiflux.speech import paths
from lexiflux.speech.bounded_process import OutputLimitError, run_bounded
from lexiflux.speech.languages import LearningLanguage
from lexiflux.speech.qwen_model import QwenModel
from lexiflux.speech.qwen_profiles import PROFILES, delivery_instruction
from lexiflux.speech.qwen_runtime import QwenRuntime
from lexiflux.speech.reference_wav import (
    MAX_REFERENCE_BYTES,
    MIN_WAV_BYTES,
    pcm_wav,
    validate_wav,
)
from lexiflux.speech.speech_backend import Speak

SYNTHESIS_TIMEOUT = 180
MAX_STDERR_BYTES = 64 * 1024
SAMPLE_RATE = 24_000
MIN_TOKEN_BUDGET = 65
MAX_INITIAL_TOKEN_BUDGET = 384
SCRIPT = Path(__file__).with_name("qwen_generate.py")


def token_budget(text: str) -> int:
    return min(
        MAX_INITIAL_TOKEN_BUDGET,
        max(MIN_TOKEN_BUDGET, len(text) // 2, len(text.split()) * 6),
    )


@dataclass
class QwenSpeech:
    runtime: QwenRuntime = field(default_factory=QwenRuntime)
    model: QwenModel = field(default_factory=QwenModel)

    async def provide_voice(self, language: LearningLanguage) -> Speak:
        if language not in PROFILES:
            raise RuntimeError(f"Qwen has no voice for {language}")
        executable = await self.runtime.provide()
        return partial(
            self.synthesize,
            executable=executable,
            model=self.model.provide(),
            language=language,
        )

    async def synthesize(
        self,
        text: str,
        *,
        executable: Path,
        model: Path,
        language: LearningLanguage,
    ) -> bytes:
        profile = PROFILES[language]
        with tempfile.TemporaryDirectory(dir=paths.speech_temp_dir()) as directory:
            root = Path(directory)
            request = root / "input.json"
            request.write_text(
                json.dumps(
                    {
                        "text": text,
                        "instruction": delivery_instruction(text, language),
                        "budget": token_budget(text),
                        "language": profile.codec,
                        "speaker": profile.speaker,
                    },
                ),
                encoding="utf-8",
            )
            try:
                output = await run_bounded(
                    executable,
                    ["-I", str(SCRIPT), str(model), str(request)],
                    cwd=root,
                    environment={
                        "PATH": os.defpath,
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
                raise RuntimeError("Qwen synthesis timed out") from None
            except OutputLimitError:
                raise RuntimeError("Qwen synthesis exceeded its output limit") from None
        if output.returncode:
            raise RuntimeError("Qwen could not synthesize a complete reference")
        audio = pcm_wav(output.stdout, SAMPLE_RATE)
        validate_wav(audio, SAMPLE_RATE)
        return audio
