from collections.abc import Awaitable, Callable
from typing import Literal, Protocol

from lexiflux.speech.languages import LearningLanguage

Speak = Callable[[str], Awaitable[bytes]]
# lexiflux has no speech setting and always passes "auto".
CoachSpeechBackend = Literal["auto", "qwen", "piper"]


class MissingVoiceError(RuntimeError):
    """No voice was provided for this learning language."""


class SpeechBackend(Protocol):
    async def provide_voice(self, language: LearningLanguage) -> Speak: ...
