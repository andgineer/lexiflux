"""Entry point for the private Qwen environment. Standard output carries PCM only."""

import contextlib
import json
import sys
from pathlib import Path

import numpy as np  # pyrefly: ignore[missing-import]
from mlx_audio.tts.utils import load_model  # pyrefly: ignore[missing-import]

TOKEN_LIMIT = 768
SAMPLE_RATE = 24_000
TEMPERATURE = 0.55


def generate(  # noqa: PLR0913 - explicit private synthesis payload
    model_path: Path,
    text: str,
    instruction: str,
    budget: int,
    language: str,
    speaker: str,
) -> bytes:
    model = load_model(model_path)
    # A take that fills the budget may have ended before the model emitted its stop token.
    for limit in (budget, min(budget * 2, TOKEN_LIMIT)):
        (result,) = model.generate_custom_voice(
            text=text,
            speaker=speaker,
            language=language,
            instruct=instruction,
            temperature=TEMPERATURE,
            max_tokens=limit,
        )
        if result.token_count < limit:
            samples = np.asarray(result.audio)
            if (
                result.sample_rate != SAMPLE_RATE
                or samples.ndim != 1
                or not samples.size
                or not np.isfinite(samples).all()
            ):
                raise RuntimeError("Qwen produced invalid speech samples")
            pcm = np.clip(samples * 32768, -32768, 32767).astype("<i2")
            if not pcm.any():
                raise RuntimeError("Qwen produced silent speech samples")
            return pcm.tobytes()
    raise RuntimeError("Qwen reached the speech token limit twice")


def main() -> None:
    with contextlib.redirect_stdout(sys.stderr):
        model_path, input_path = map(Path, sys.argv[1:])
        request = json.loads(input_path.read_text(encoding="utf-8"))
        pcm = generate(
            model_path,
            request["text"],
            request["instruction"],
            request["budget"],
            request["language"],
            request["speaker"],
        )
    sys.stdout.buffer.write(pcm)


if __name__ == "__main__":
    main()
