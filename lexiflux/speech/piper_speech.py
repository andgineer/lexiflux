import hashlib
import json
import tempfile
from functools import partial
from pathlib import Path
from typing import Any, cast

from lexiflux.speech import paths
from lexiflux.speech.bounded_process import OutputLimitError, run_bounded
from lexiflux.speech.languages import CATALOG, LEARNING_LANGUAGES, LearningLanguage
from lexiflux.speech.reference_wav import (
    MAX_REFERENCE_BYTES,
    MAX_SAMPLE_RATE,
    MIN_SAMPLE_RATE,
    MIN_WAV_BYTES,
    pcm_wav,
)
from lexiflux.speech.speech_backend import MissingVoiceError, Speak
from lexiflux.speech.voice_file import (
    VOICE_FIELDS,
    configured_voice_file,
    read_voice_file,
    strings,
)
from lexiflux.speech.voice_provisioning import VoiceProvisioner

MAX_STDERR_BYTES = 64 * 1024
LOCALES: dict[LearningLanguage, str] = {
    language: entry["voice"]["locale"] for language, entry in CATALOG.items()
}


def _verified_settings(voice: dict[str, Any]) -> dict[str, Any]:
    model = Path(voice["model"])
    config = Path(voice["config"])
    for path, digest in ((model, voice["model_sha256"]), (config, voice["config_sha256"])):
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError("Piper model or configuration checksum mismatch")
    return cast(dict[str, Any], json.loads(config.read_text(encoding="utf-8")))


class PiperSpeech:
    # Test-only fake controls share this constructor with the real voice source.
    def __init__(  # noqa: PLR0913
        self,
        config_path: Path | None,
        fake: bool = False,
        fake_failures: int = 0,
        timeout: float = 60,
        fake_voices: tuple[LearningLanguage, ...] = LEARNING_LANGUAGES,
        provisioner: VoiceProvisioner | None = None,
    ):
        self.config_path = config_path
        self.provisioner = provisioner
        self.fake = fake
        self.fake_failures = fake_failures
        self.timeout = timeout
        self.fake_voices = fake_voices

    async def provide_voice(self, language: LearningLanguage) -> Speak:
        """Provision and check the voice before making any preparation calls."""
        if self.provisioner and not self.fake:
            await self.provisioner.provide(language)
        self.check_voice(language)
        return partial(self.synthesize, language=language)

    def check_voice(self, language: LearningLanguage) -> None:
        """Fails before any preparation work when the language has no usable voice."""
        if self.fake:
            if language not in self.fake_voices:
                raise MissingVoiceError(f"No fake voice for {language}")
            return
        self._configuration(language)

    async def synthesize(self, text: str, language: LearningLanguage) -> bytes:
        if self.fake_failures:
            self.fake_failures -= 1
            raise RuntimeError("Synthetic preparation failure; correct the setup and retry")
        if self.fake:
            self.check_voice(language)
            return pcm_wav(b"\x00\x00" * 2_205, 22_050)
        runtime, voice, settings = self._configuration(language)
        executable = Path(runtime["executable"])
        model = Path(voice["model"])
        config = Path(voice["config"])
        # onnxruntime otherwise keeps a telemetry device id in the home folder, even without HOME.
        environment = {
            "PATH": str(executable.parent),
            "LANG": "C.UTF-8",
            "ORT_DISABLE_TELEMETRY": "1",
        }
        await self._verify_runtime(executable, str(runtime["runtime_version"]), environment)
        sample_rate = int(settings["audio"]["sample_rate"])
        with tempfile.TemporaryDirectory(dir=paths.speech_temp_dir()) as directory:
            root = Path(directory)
            input_path = root / "input.txt"
            input_path.write_text(text, encoding="utf-8")
            try:
                result = await run_bounded(
                    executable,
                    [
                        "-I",
                        "-m",
                        "piper",
                        "--model",
                        str(model),
                        "--config",
                        str(config),
                        "--input-file",
                        str(input_path),
                        "--output-raw",
                        "--speaker",
                        "0",
                    ],
                    cwd=root,
                    environment=environment,
                    timeout=self.timeout,
                    stdout_limit=MAX_REFERENCE_BYTES - MIN_WAV_BYTES,
                    stderr_limit=MAX_STDERR_BYTES,
                )
            except TimeoutError:
                raise RuntimeError("Piper timed out; correct the setup and retry") from None
            except OutputLimitError:
                raise RuntimeError("Piper exceeded a bounded output limit") from None
            if result.returncode or result.stderr:
                raise RuntimeError("Piper failed; no reference audio was accepted")
            if not result.stdout:
                raise RuntimeError("Piper produced no audio")
            return pcm_wav(result.stdout, sample_rate)

    def _configuration(
        self,
        language: LearningLanguage,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        if not self.config_path:
            raise RuntimeError("Piper has no voice file")
        runtime = read_voice_file(self.config_path)
        voices = runtime["voices"]
        try:
            if language not in voices:
                raise MissingVoiceError(f"Piper has no voice for {LOCALES[language]}")
            voice = strings(voices[language], VOICE_FIELDS)
            if not Path(runtime["executable"]).is_file():
                raise RuntimeError("Piper executable does not exist")
            settings = _verified_settings(voice)
            locale = settings.get("language", {}).get("code", "").replace("_", "-")
            sample_rate = int(settings.get("audio", {}).get("sample_rate", 0))
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError("Piper voice configuration is malformed") from error
        if locale != LOCALES[language]:
            raise RuntimeError(f"Piper's {language} voice must be {LOCALES[language]}")
        if not MIN_SAMPLE_RATE <= sample_rate <= MAX_SAMPLE_RATE:
            raise RuntimeError("Piper voice has an unsupported sample rate")
        return runtime, voice, settings

    async def _verify_runtime(
        self,
        executable: Path,
        expected: str,
        environment: dict[str, str],
    ) -> None:
        try:
            result = await run_bounded(
                executable,
                [
                    "-I",
                    "-c",
                    "import importlib.metadata as m;print(m.version('piper-tts'))",
                ],
                cwd=executable.parent,
                environment=environment,
                timeout=min(max(self.timeout, 1), 10),
                stdout_limit=256,
                stderr_limit=4_096,
            )
        except (TimeoutError, OutputLimitError) as error:
            raise RuntimeError("Piper runtime identity check failed") from error
        if result.returncode or result.stderr or result.stdout.decode().strip() != expected:
            raise RuntimeError("Piper runtime version does not match its configuration")


def configured_piper() -> PiperSpeech:
    voice_file = configured_voice_file()
    return PiperSpeech(voice_file, provisioner=VoiceProvisioner(voice_file))
