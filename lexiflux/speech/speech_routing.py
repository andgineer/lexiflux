import sys
from dataclasses import dataclass

from lexiflux.speech.languages import LearningLanguage
from lexiflux.speech.piper_speech import configured_piper
from lexiflux.speech.qwen_profiles import PROFILES
from lexiflux.speech.qwen_speech import QwenSpeech
from lexiflux.speech.reference_wav import validate_wav
from lexiflux.speech.speech_backend import CoachSpeechBackend, Speak, SpeechBackend
from lexiflux.speech.speech_platform import supports_native_speech
from lexiflux.speech.styletts_speech import StyleTTSSpeech

EXPECTED_FAILURES = (OSError, ValueError, RuntimeError)
QWEN_UNSUPPORTED = "Qwen needs an Apple silicon Mac with macOS 14 or later."


@dataclass
class SpeechRouter:
    piper: SpeechBackend
    qwen: SpeechBackend | None = None
    serbian: SpeechBackend | None = None

    async def provide_voice(self, language: LearningLanguage, backend: CoachSpeechBackend) -> Speak:
        name, voice = self._preferred(language)
        if voice is None and name == "Qwen" and backend == "qwen":
            raise RuntimeError(QWEN_UNSUPPORTED)
        if voice is None or backend == "piper":
            print(
                f"Coach is using Piper for {language} reference audio.",
                file=sys.stderr,
                flush=True,
            )
            return await self.piper.provide_voice(language)
        try:
            speak = await voice.provide_voice(language)
        except EXPECTED_FAILURES as error:
            if backend == "qwen":
                raise
            return await self._fallback(language, f"{name} setup", error)

        print(f"Coach is using {name} for {language} reference audio.", file=sys.stderr, flush=True)

        async def speak_reference(text: str) -> bytes:
            try:
                audio = await speak(text)
                validate_wav(audio)
                return audio
            except EXPECTED_FAILURES as error:
                if backend == "qwen":
                    raise
                piper = await self._fallback(language, f"{name} synthesis", error)
                return await piper(text)

        return speak_reference

    def _preferred(self, language: LearningLanguage) -> tuple[str, SpeechBackend | None]:
        if language == "sr":
            return "StyleTTS2", self.serbian
        if language in PROFILES:
            return "Qwen", self.qwen
        return "Piper", None

    async def _fallback(self, language: LearningLanguage, step: str, error: Exception) -> Speak:
        print(
            f"Coach is using Piper after {step} was unavailable: {error}",
            file=sys.stderr,
            flush=True,
        )
        return await self.piper.provide_voice(language)


def configured_speech() -> SpeechRouter:
    piper = configured_piper()
    if piper.fake or not supports_native_speech():
        return SpeechRouter(piper)
    return SpeechRouter(piper, QwenSpeech(), StyleTTSSpeech())
