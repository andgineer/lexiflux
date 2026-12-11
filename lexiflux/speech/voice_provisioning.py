import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from lexiflux.speech import paths
from lexiflux.speech.languages import CATALOG, LearningLanguage
from lexiflux.speech.paths import runtime_python, speech_data_dir
from lexiflux.speech.piper_runtime import PIPER_VERSION, install_runtime
from lexiflux.speech.voice_download import PinnedFile, download, verified_file
from lexiflux.speech.voice_file import (
    VOICE_FIELDS,
    read_voice_file,
    strings,
    voice_cache_dir,
    write_voice_file,
)

VOICE_SOURCE = "https://huggingface.co/rhasspy/piper-voices/resolve"
RUNTIME_DIR = f"piper-{PIPER_VERSION}"

Installer = Callable[[Path], Awaitable[Path]]
Downloader = Callable[[PinnedFile, Path], None]


@dataclass(frozen=True)
class PinnedVoice:
    language: str
    name: str
    folder: str
    revision: str
    source: str
    locale: str
    model_sha256: str
    model_size: int
    config_sha256: str
    config_size: int

    def files(self, cache: Path) -> tuple[tuple[PinnedFile, Path], tuple[PinnedFile, Path]]:
        # A voice name such as pt_PT-tugão-medium needs escaping in its address.
        base = f"{VOICE_SOURCE}/{quote(f'{self.revision}/{self.source}/{self.name}.onnx')}"
        directory = cache / self.folder
        return (
            (PinnedFile(base, self.model_sha256, self.model_size), directory / f"{self.name}.onnx"),
            (
                PinnedFile(f"{base}.json", self.config_sha256, self.config_size),
                directory / f"{self.name}.onnx.json",
            ),
        )

    def entry(self, cache: Path) -> dict[str, str]:
        (model, model_path), (config, config_path) = self.files(cache)
        return {
            "model": str(model_path),
            "model_sha256": model.sha256,
            "config": str(config_path),
            "config_sha256": config.sha256,
            "voice": self.name,
            "locale": self.locale,
        }


PINNED_VOICES: dict[LearningLanguage, PinnedVoice] = {
    language: PinnedVoice(language=entry["name"], **entry["voice"])
    for language, entry in CATALOG.items()
}


def _missing(files: tuple[tuple[PinnedFile, Path], ...]) -> list[tuple[PinnedFile, Path]]:
    return [(pinned, path) for pinned, path in files if not verified_file(path, pinned)]


def _usable(entry: object) -> bool:
    try:
        voice = strings(entry, VOICE_FIELDS)
        for name in ("model", "config"):
            with Path(voice[name]).open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != voice[f"{name}_sha256"]:
                    return False
    except (OSError, TypeError):
        return False
    return True


def announce_line(line: str) -> None:
    print(line, flush=True)


def _shared_runtime_dir() -> Path | None:
    shared = paths.shared_data_dir()
    return shared / RUNTIME_DIR if shared is not None else None


def _shared_cache_dir() -> Path | None:
    shared = paths.shared_cache_dir()
    return voice_cache_dir(shared) if shared is not None else None


@dataclass
class VoiceProvisioner:
    voice_file: Path
    runtime_dir: Path = field(default_factory=lambda: speech_data_dir() / RUNTIME_DIR)
    cache_dir: Path = field(default_factory=voice_cache_dir)
    installer: Installer = install_runtime
    downloader: Downloader = download
    announce: Callable[[str], None] = announce_line
    # phrase-gym's folders, read only: what passes its checks there is used in place.
    shared_runtime_dir: Path | None = field(default_factory=_shared_runtime_dir)
    shared_cache_dir: Path | None = field(default_factory=_shared_cache_dir)

    async def provide(self, language: LearningLanguage) -> None:
        pinned = PINNED_VOICES.get(language)
        if pinned is None:
            return
        if not self.voice_file.exists():
            executable = await self._runtime()
            document: dict[str, Any] = {
                "executable": str(executable),
                "runtime_version": PIPER_VERSION,
                "voices": {},
            }
        else:
            document = read_voice_file(self.voice_file)
        changed = not self.voice_file.exists()
        # A runtime or voice gone since it was chosen (a shared file removed) is chosen again.
        if not Path(document["executable"]).is_file():
            document["executable"] = str(await self._runtime())
            changed = True
        current = document["voices"].get(language)
        if current is None or not _usable(current):
            document["voices"][language] = self._voice(pinned)
            changed = changed or document["voices"][language] != current
        if changed:
            write_voice_file(self.voice_file, document)

    def _voice(self, pinned: PinnedVoice) -> dict[str, str]:
        shared = self.shared_cache_dir
        if shared is not None and not _missing(pinned.files(shared)):
            return pinned.entry(shared)
        self._fetch(pinned)
        return pinned.entry(self.cache_dir)

    async def _runtime(self) -> Path:
        if self.shared_runtime_dir is not None:
            shared = runtime_python(self.shared_runtime_dir)
            if shared.is_file():
                return shared
        executable = runtime_python(self.runtime_dir)
        if executable.is_file():
            return executable
        if self.runtime_dir.exists():
            raise RuntimeError(
                f"The Piper runtime folder {self.runtime_dir} is incomplete; "
                "remove it so Coach can install the runtime again",
            )
        self.announce(
            "Coach is installing its Piper speech runtime once; this card takes a few minutes.",
        )
        return await self.installer(self.runtime_dir)

    def _fetch(self, pinned: PinnedVoice) -> None:
        missing = _missing(pinned.files(self.cache_dir))
        if not missing:
            return
        megabytes = sum(file.size for file, _ in missing) / 1_000_000
        self.announce(
            f"Coach is downloading the {pinned.language} voice {pinned.name} "
            f"({megabytes:.0f} MB) once; this card takes longer.",
        )
        for file, path in missing:
            path.unlink(missing_ok=True)
            self.downloader(file, path)
