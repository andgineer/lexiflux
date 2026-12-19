from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from lexiflux.speech import paths
from lexiflux.speech.paths import speech_cache_dir
from lexiflux.speech.qwen_model import PinnedModel
from lexiflux.speech.voice_download import PinnedFile, download

MODEL = "adlinga/styletts2-76m-serbian"
REVISION = "5b451e8a938f94b4c38b6158fc72be74c67a0a09"
MANIFEST = Path(__file__).with_name("styletts_model_files.json")


def _shared_model() -> Path | None:
    shared = paths.shared_cache_dir()
    return shared / f"styletts-{REVISION}" if shared is not None else None


@dataclass
class StyleTTSModel(PinnedModel):
    repo: ClassVar[str] = MODEL
    revision: ClassVar[str] = REVISION
    name: ClassVar[str] = "StyleTTS2"
    announcement: ClassVar[str] = (
        "Coach is downloading the StyleTTS2 Serbian voice ({megabytes:.0f} MB) once."
    )
    replaces_unverified: ClassVar[bool] = True

    directory: Path = field(default_factory=lambda: speech_cache_dir() / f"styletts-{REVISION}")
    manifest: Path = MANIFEST
    fetch: Callable[[PinnedFile, Path], None] = download
    # phrase-gym's verified model, used in place.
    shared: Path | None = field(default_factory=lambda: _shared_model())
