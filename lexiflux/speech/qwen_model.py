import json
import tempfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from lexiflux.speech import paths
from lexiflux.speech.paths import speech_cache_dir
from lexiflux.speech.voice_download import PinnedFile, download, verified_file

MODEL = "mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit"
REVISION = "41d3337e8b7f2843a75841595fc14e4b9a7a4b96"
MANIFEST = Path(__file__).with_name("qwen_model_files.json")


def _shared_model() -> Path | None:
    shared = paths.shared_cache_dir()
    return shared / f"qwen-{REVISION}" if shared is not None else None


@dataclass
class QwenModel:
    directory: Path = field(default_factory=lambda: speech_cache_dir() / f"qwen-{REVISION}")
    manifest: Path = MANIFEST
    fetch: Callable[[PinnedFile, Path], None] = download
    # phrase-gym's verified model, used in place; never handed to the download, which recreates it.
    shared: Path | None = field(default_factory=lambda: _shared_model())

    def provide(self) -> Path:
        files = {
            Path(name): PinnedFile(
                f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}",
                details["sha256"],
                details["size"],
            )
            for name, details in json.loads(self.manifest.read_text(encoding="utf-8")).items()
        }
        if self.shared is not None and self.shared.is_dir():
            with suppress(OSError, RuntimeError):
                self._verify(self.shared, files)
                return self.shared
        if self.directory.exists():
            self._verify(self.directory, files)
            return self.directory

        megabytes = sum(file.size for file in files.values()) / 1_000_000
        print(f"Coach is downloading the Qwen English voice ({megabytes:.0f} MB) once.", flush=True)
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.directory.parent, prefix=".qwen-") as temp:
            staging = Path(temp) / "model"
            staging.mkdir()
            for path, pinned in files.items():
                self.fetch(pinned, staging / path)
            self._verify(staging, files)
            try:
                staging.rename(self.directory)
            except OSError:
                # A concurrent Coach can publish the same verified revision first.
                if not self.directory.is_dir():
                    raise
                self._verify(self.directory, files)
        return self.directory

    @staticmethod
    def _verify(directory: Path, files: dict[Path, PinnedFile]) -> None:
        actual = {
            path.relative_to(directory)
            for path in directory.rglob("*")
            if path.is_file() or path.is_symlink()
        }
        if actual != files.keys() or any(
            (directory / path).is_symlink() or not verified_file(directory / path, pinned)
            for path, pinned in files.items()
        ):
            raise RuntimeError(
                f"Qwen model files failed verification in {directory}. "
                "Remove that cache folder and retry to download verified files.",
            )
