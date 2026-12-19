import os
import sys
from pathlib import Path

from django.conf import settings
from llmbroker.standalone.secrets import parse_env_file

from lexiflux.language import broker

SPEECH_HOME = Path(settings.BASE_DIR) / ".speech"
SHARED_CACHE_ENV = "LEXIFLUX_SPEECH_CACHE"
SHARED_DATA_ENV = "LEXIFLUX_SPEECH_DATA"
PHRASE_GYM_APP = "io.github.andgineer.Phrase-Gym-Coach"


def speech_env_file() -> Path:
    return broker.env_file()


def speech_data_dir() -> Path:
    return SPEECH_HOME / "data"


def speech_cache_dir() -> Path:
    return SPEECH_HOME / "cache"


def speech_temp_dir() -> Path:
    # tempfile silently falls back to the system temp folder when TMPDIR does not exist.
    folder = SPEECH_HOME / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def phrase_gym_dir() -> Path | None:
    """phrase-gym's own speech folder on a Mac; elsewhere only the variables name one."""
    if sys.platform != "darwin":
        return None
    return Path.home() / "Library" / "Application Support" / PHRASE_GYM_APP


def _configured(name: str) -> Path | None:
    value = os.environ.get(name, "").strip()
    if not value:
        try:
            values = parse_env_file(speech_env_file().read_text(encoding="utf-8"))
        except OSError:
            values = {}
        value = (values.get(name) or "").strip()
    return Path(value).expanduser() if value else None


def _found(inside: str) -> Path | None:
    folder = phrase_gym_dir()
    return folder / inside if folder is not None and (folder / inside).is_dir() else None


def shared_data_dir() -> Path | None:
    """phrase-gym's runtimes, read only: used in place."""
    return _configured(SHARED_DATA_ENV) or _found(".")


def shared_cache_dir() -> Path | None:
    """phrase-gym's models and voices, read only: used in place."""
    return _configured(SHARED_CACHE_ENV) or _found("models")


def runtime_python(root: Path) -> Path:
    return root / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
