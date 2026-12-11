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
DELIVERY = "Natural connected American English at casual conversation speed."
SCRIPT = Path(__file__).with_name("qwen_generate.py")


def delivery_instruction(text: str) -> str:
    start = text.lstrip().lower().replace("’", "'")
    if start.startswith(("i don't think", "i'm concerned", "i'm worried")):
        return f"{DELIVERY} Flag a realistic concern to a colleague in a calm, tactful way."
    if text.rstrip().endswith("?"):
        return f"{DELIVERY} Ask the question with genuine interest in one smooth turn."
    return DELIVERY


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
        if language != "en":
            raise RuntimeError("Qwen is configured only for English")
        executable = await self.runtime.provide()
        return partial(self.synthesize, executable=executable, model=self.model.provide())

    async def synthesize(self, text: str, *, executable: Path, model: Path) -> bytes:
        with tempfile.TemporaryDirectory(dir=paths.speech_temp_dir()) as directory:
            root = Path(directory)
            request = root / "input.json"
            request.write_text(
                json.dumps(
                    {
                        "text": text,
                        "instruction": delivery_instruction(text),
                        "budget": token_budget(text),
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
            raise RuntimeError("Qwen could not synthesize a complete English reference")
        audio = pcm_wav(output.stdout, SAMPLE_RATE)
        validate_wav(audio, SAMPLE_RATE)
        return audio
