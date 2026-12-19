import json
import shutil
import tempfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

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
class PinnedModel:
    """Hugging Face files pinned by size and SHA-256, downloaded once into a verified folder."""

    repo: ClassVar[str]
    revision: ClassVar[str]
    name: ClassVar[str]
    announcement: ClassVar[str]
    # Delete an own folder that fails verification and download it again, with no step by hand.
    replaces_unverified: ClassVar[bool] = False

    directory: Path
    manifest: Path
    fetch: Callable[[PinnedFile, Path], None] = download
    # A verified copy used in place; never handed to the download, which recreates it.
    shared: Path | None = None

    def pinned_files(self) -> dict[Path, PinnedFile]:
        return {
            Path(name): PinnedFile(
                f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{name}",
                details["sha256"],
                details["size"],
            )
            for name, details in json.loads(self.manifest.read_text(encoding="utf-8")).items()
        }

    def present(self) -> Path | None:
        """The verified folder if it is already there; never downloads."""
        files = self.pinned_files()
        for directory in (self.shared, self.directory):
            if directory is not None and directory.is_dir():
                with suppress(OSError, RuntimeError):
                    self._verify(directory, files)
                    return directory
        return None

    def provide(self) -> Path:
        files = self.pinned_files()
        if self.shared is not None and self.shared.is_dir():
            with suppress(OSError, RuntimeError):
                self._verify(self.shared, files)
                return self.shared
        if self.directory.exists():
            try:
                self._verify(self.directory, files)
                return self.directory
            except RuntimeError:
                if not self.replaces_unverified:
                    raise
            shutil.rmtree(self.directory)

        megabytes = sum(file.size for file in files.values()) / 1_000_000
        print(self.announcement.format(megabytes=megabytes), flush=True)
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=self.directory.parent,
            prefix=f".{self.name.lower()}-",
        ) as temp:
            staging = Path(temp) / "model"
            staging.mkdir()
            for path, pinned in files.items():
                self.fetch(pinned, staging / path)
            self._verify(staging, files)
            try:
                staging.rename(self.directory)
            except OSError:
                # A concurrent process can publish the same verified revision first.
                if not self.directory.is_dir():
                    raise
                self._verify(self.directory, files)
        return self.directory

    def _verify(self, directory: Path, files: dict[Path, PinnedFile]) -> None:
        actual = {
            path.relative_to(directory)
            for path in directory.rglob("*")
            if path.is_file() or path.is_symlink()
        }
        if actual != files.keys() or any(
            (directory / path).is_symlink() or not verified_file(directory / path, pinned)
            for path, pinned in files.items()
        ):
            hint = (
                ""
                if self.replaces_unverified
                else " Remove that cache folder and retry to download verified files."
            )
            raise RuntimeError(f"{self.name} model files failed verification in {directory}.{hint}")


@dataclass
class QwenModel(PinnedModel):
    repo: ClassVar[str] = MODEL
    revision: ClassVar[str] = REVISION
    name: ClassVar[str] = "Qwen"
    announcement: ClassVar[str] = (
        "Coach is downloading the Qwen multilingual voice ({megabytes:.0f} MB) once."
    )

    directory: Path = field(default_factory=lambda: speech_cache_dir() / f"qwen-{REVISION}")
    manifest: Path = MANIFEST
    fetch: Callable[[PinnedFile, Path], None] = download
    # phrase-gym's verified model, used in place; never handed to the download, which recreates it.
    shared: Path | None = field(default_factory=lambda: _shared_model())
