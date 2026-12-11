import sys
from dataclasses import dataclass

from lexiflux.speech.languages import LearningLanguage
from lexiflux.speech.piper_speech import configured_piper
from lexiflux.speech.qwen_runtime import supports_qwen
from lexiflux.speech.qwen_speech import QwenSpeech
from lexiflux.speech.reference_wav import validate_wav
from lexiflux.speech.speech_backend import CoachSpeechBackend, Speak, SpeechBackend

EXPECTED_FAILURES = (OSError, ValueError, RuntimeError)
QWEN_UNSUPPORTED = "Qwen needs an Apple silicon Mac with native Python 3.13 and macOS 14 or later."


@dataclass
class SpeechRouter:
    piper: SpeechBackend
    qwen: SpeechBackend | None = None

    async def provide_voice(self, language: LearningLanguage, backend: CoachSpeechBackend) -> Speak:
        # Qwen voices English only; every other language uses its Piper voice.
        if language != "en" or backend == "piper":
            print(
                f"Coach is using Piper for {language} reference audio.",
                file=sys.stderr,
                flush=True,
            )
            return await self.piper.provide_voice(language)
        try:
            if self.qwen is None:
                raise RuntimeError(QWEN_UNSUPPORTED)
            speak = await self.qwen.provide_voice(language)
        except EXPECTED_FAILURES as error:
            if backend == "qwen":
                raise
            return await self._fallback(language, "setup", error)

        print(f"Coach is using Qwen for {language} reference audio.", file=sys.stderr, flush=True)

        async def speak_english(text: str) -> bytes:
            try:
                audio = await speak(text)
                validate_wav(audio)
                return audio
            except EXPECTED_FAILURES as error:
                if backend == "qwen":
                    raise
                piper = await self._fallback(language, "synthesis", error)
                return await piper(text)

        return speak_english

    async def _fallback(self, language: LearningLanguage, step: str, error: Exception) -> Speak:
        print(
            f"Coach is using Piper after Qwen {step} was unavailable: {error}",
            file=sys.stderr,
            flush=True,
        )
        return await self.piper.provide_voice(language)


def configured_speech() -> SpeechRouter:
    piper = configured_piper()
    qwen = QwenSpeech() if not piper.fake and supports_qwen() else None
    return SpeechRouter(piper, qwen)
