import json
from importlib.resources import files
from typing import Any

# Each language with a pinned Piper voice; adding a language is adding its phrase-gym catalog entry.
CATALOG: dict[str, dict[str, Any]] = json.loads(
    files("lexiflux.speech").joinpath("learning_languages.json").read_text(encoding="utf-8"),
)
LANGUAGE_NAMES: dict[str, str] = {code: entry["name"] for code, entry in CATALOG.items()}
LEARNING_LANGUAGES: tuple[str, ...] = tuple(LANGUAGE_NAMES)
# A lexiflux language code; only codes in CATALOG have a voice.
LearningLanguage = str
