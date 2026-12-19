"""Private CPU entry point; stdout contains mono 24 kHz signed 16-bit PCM."""

import contextlib
import json
import sys
from pathlib import Path

import espeakng_loader  # pyrefly: ignore[missing-import]
import numpy as np  # pyrefly: ignore[missing-import]
import torch  # pyrefly: ignore[missing-import]

# The parent verifies every file in this pinned bundle before launching this isolated process.
sys.path.insert(0, sys.argv[1])
from serbian_tts import SerbianTTS  # noqa: E402 # pyrefly: ignore[missing-import]

SAMPLE_RATE = 24_000


def main() -> None:
    with contextlib.redirect_stdout(sys.stderr):
        torch.set_num_threads(2)
        torch.manual_seed(42)
        # A short alias avoids eSpeak's path limit without changing its data.
        data = Path.cwd() / "espeak-ng-data"
        data.symlink_to(espeakng_loader.get_data_path(), target_is_directory=True)
        espeakng_loader.get_data_path = lambda: "espeak-ng-data"
        model = SerbianTTS(model_dir=sys.argv[1], device="cpu")
        request = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        samples = model.synthesize(request["text"], "businessman").numpy()
        if model.sample_rate != SAMPLE_RATE or samples.ndim != 1 or not np.isfinite(samples).all():
            raise RuntimeError("StyleTTS2 produced invalid samples")
        # libsndfile's PCM_16 conversion used by the audition rounds down rather than to nearest.
        pcm = np.clip(np.floor(samples * 32768), -32768, 32767).astype("<i2")
        if not pcm.any():
            raise RuntimeError("StyleTTS2 produced silent samples")
    sys.stdout.buffer.write(pcm.tobytes())


if __name__ == "__main__":
    main()
