import dataclasses
import hashlib
import json
import shutil
from pathlib import Path

import allure
import pytest

from lexiflux.speech import paths, voice_provisioning
from lexiflux.speech.languages import LEARNING_LANGUAGES, LearningLanguage
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.piper_speech import PiperSpeech, configured_piper
from lexiflux.speech.voice_download import DownloadError, PinnedFile
from lexiflux.speech.voice_provisioning import PINNED_VOICES, PinnedVoice, VoiceProvisioner
from tests.fake_piper import voice_setup
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

REAL_PINS = dict(PINNED_VOICES)
CONTENT = {
    f"{voice.name}{suffix}": f"{voice.name}{suffix} bytes".encode()
    for voice in REAL_PINS.values()
    for suffix in (".onnx", ".onnx.json")
}


@pytest.fixture(autouse=True)
def small_pins(monkeypatch: pytest.MonkeyPatch) -> None:
    for language, voice in REAL_PINS.items():
        model, config = CONTENT[f"{voice.name}.onnx"], CONTENT[f"{voice.name}.onnx.json"]
        small = dataclasses.replace(
            voice,
            model_sha256=hashlib.sha256(model).hexdigest(),
            model_size=len(model),
            config_sha256=hashlib.sha256(config).hexdigest(),
            config_size=len(config),
        )
        monkeypatch.setitem(voice_provisioning.PINNED_VOICES, language, small)


class FakeSources:
    def __init__(self, failures: int = 0):
        self.fetched: list[str] = []
        self.failures = failures

    def __call__(self, pinned: PinnedFile, destination: Path) -> None:
        self.fetched.append(pinned.url.rsplit("/", 1)[1])
        if self.failures:
            self.failures -= 1
            raise DownloadError(f"Could not download {pinned.url}: timed out")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(CONTENT[destination.name])


class FakeInstaller:
    def __init__(self) -> None:
        self.targets: list[Path] = []

    async def __call__(self, target: Path) -> Path:
        self.targets.append(target)
        python = runtime_python(target)
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")
        return python


def provisioner(tmp_path: Path, voice_file: Path, sources: FakeSources) -> VoiceProvisioner:
    return VoiceProvisioner(
        voice_file,
        tmp_path / "data" / "piper-1.8.0",
        tmp_path / "cache",
        FakeInstaller(),
        sources,
        lambda _line: None,
    )


def provide(subject: VoiceProvisioner, language: LearningLanguage) -> None:
    run_async(subject.provide(language))


def test_lexiflux_defaults_to_its_own_speech_folders(tmp_path: Path) -> None:
    speech = configured_piper()
    assert speech.provisioner is not None
    home = tmp_path / ".speech"
    assert speech.config_path == home / "data" / "piper-voice.json"
    assert speech.provisioner.voice_file == speech.config_path
    assert speech.provisioner.runtime_dir == home / "data" / "piper-1.8.0"
    assert speech.provisioner.cache_dir == home / "cache" / "voices"
    assert speech.provisioner.shared_runtime_dir is None
    assert speech.provisioner.shared_cache_dir is None


def test_the_shared_folders_come_from_the_environment_then_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "speech.env"
    env_file.write_text(
        f"LEXIFLUX_SPEECH_CACHE={tmp_path}/pg-cache\nLEXIFLUX_SPEECH_DATA=~/pg-data\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "speech_env_file", lambda: env_file)
    monkeypatch.setenv("LEXIFLUX_SPEECH_CACHE", "  ")
    monkeypatch.setenv("LEXIFLUX_SPEECH_DATA", str(tmp_path / "env-data"))
    provisioner = configured_piper().provisioner
    assert provisioner is not None
    assert provisioner.shared_cache_dir == tmp_path / "pg-cache" / "voices"
    assert provisioner.shared_runtime_dir == tmp_path / "env-data" / "piper-1.8.0"
    monkeypatch.delenv("LEXIFLUX_SPEECH_DATA")
    assert paths.shared_data_dir() == Path("~/pg-data").expanduser()
    # The voice file stays lexiflux's own whatever is shared.
    assert configured_piper().config_path == tmp_path / ".speech" / "data" / "piper-voice.json"


def test_blank_variables_mean_no_shared_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "speech.env"
    env_file.write_text("LEXIFLUX_SPEECH_CACHE=\nLEXIFLUX_SPEECH_DATA=  \n", encoding="utf-8")
    monkeypatch.setattr(paths, "speech_env_file", lambda: env_file)
    monkeypatch.setenv("LEXIFLUX_SPEECH_CACHE", "")
    assert paths.shared_cache_dir() is None
    assert paths.shared_data_dir() is None


def test_a_first_card_installs_the_runtime_and_only_its_own_voice(tmp_path: Path) -> None:
    voice_file = tmp_path / "data" / "piper-voice.json"
    sources = FakeSources()
    subject = provisioner(tmp_path, voice_file, sources)
    lines: list[str] = []
    subject.announce = lines.append
    provide(subject, "en")
    assert sources.fetched == ["en_US-ljspeech-medium.onnx", "en_US-ljspeech-medium.onnx.json"]
    document = json.loads(voice_file.read_text(encoding="utf-8"))
    assert document["executable"] == str(runtime_python(tmp_path / "data" / "piper-1.8.0"))
    assert document["runtime_version"] == "1.8.0"
    assert document["voices"] == {"en": PINNED_VOICES["en"].entry(tmp_path / "cache")}
    assert lines == [
        "Coach is installing its Piper speech runtime once; this card takes a few minutes.",
        "Coach is downloading the English voice en_US-ljspeech-medium (0 MB) once; "
        "this card takes longer.",
    ]
    provide(subject, "en")
    assert len(sources.fetched) == 2
    assert len(lines) == 2


def test_an_existing_voice_file_is_kept_and_only_a_missing_language_is_added(
    tmp_path: Path,
) -> None:
    voice_file = voice_setup(tmp_path, languages=("en",))
    document = json.loads(voice_file.read_text(encoding="utf-8"))
    document["note"] = "kept"
    voice_file.write_text(json.dumps(document), encoding="utf-8")
    before = voice_file.read_bytes()
    sources = FakeSources()
    subject = provisioner(tmp_path, voice_file, sources)
    provide(subject, "en")
    assert voice_file.read_bytes() == before
    assert sources.fetched == []
    provide(subject, "de")
    assert sources.fetched == ["de_DE-thorsten-medium.onnx", "de_DE-thorsten-medium.onnx.json"]
    extended = json.loads(voice_file.read_text(encoding="utf-8"))
    assert extended["voices"].pop("de") == PINNED_VOICES["de"].entry(tmp_path / "cache")
    assert extended == document
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "is malformed"),
        ('{"executable": "/piper/python", "runtime_version": "1.8.0"}', "is malformed"),
        (
            '{"executable": "/piper/python", "runtime_version": "1.8.0", "model": "/m.onnx"}',
            "old single-voice format",
        ),
    ],
)
def test_an_invalid_voice_file_is_reported_and_never_replaced(
    tmp_path: Path, content: str, message: str
) -> None:
    voice_file = tmp_path / "piper-voice.json"
    voice_file.write_text(content, encoding="utf-8")
    sources = FakeSources()
    subject = provisioner(tmp_path, voice_file, sources)
    with pytest.raises(RuntimeError, match=message):
        provide(subject, "de")
    assert voice_file.read_text(encoding="utf-8") == content
    assert sources.fetched == []


def test_a_cleared_voice_cache_and_runtime_are_restored(tmp_path: Path) -> None:
    voice_file = tmp_path / "data" / "piper-voice.json"
    sources = FakeSources()
    subject = provisioner(tmp_path, voice_file, sources)
    provide(subject, "de")
    before = voice_file.read_bytes()
    (tmp_path / "cache" / "thorsten-medium" / "de_DE-thorsten-medium.onnx").unlink()
    shutil.rmtree(tmp_path / "data" / "piper-1.8.0")
    provide(subject, "de")
    assert sources.fetched[-1] == "de_DE-thorsten-medium.onnx"
    assert runtime_python(tmp_path / "data" / "piper-1.8.0").is_file()
    assert voice_file.read_bytes() == before


def test_a_corrupted_cached_voice_of_the_pinned_size_is_downloaded_again(tmp_path: Path) -> None:
    sources = FakeSources()
    subject = provisioner(tmp_path, tmp_path / "data" / "piper-voice.json", sources)
    provide(subject, "en")
    model = tmp_path / "cache" / "ljspeech-medium" / "en_US-ljspeech-medium.onnx"
    model.write_bytes(b"x" * model.stat().st_size)
    provide(subject, "en")
    assert sources.fetched[-1] == "en_US-ljspeech-medium.onnx"
    assert model.read_bytes() == CONTENT["en_US-ljspeech-medium.onnx"]


def test_the_pinned_voices_are_the_published_v1_files() -> None:
    english, german = REAL_PINS["en"], REAL_PINS["de"]
    (model, _), (config, _) = english.files(Path("/cache"))
    assert model.url == (
        "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/"
        "en/en_US/ljspeech/medium/en_US-ljspeech-medium.onnx"
    )
    assert (model.sha256, model.size, config.sha256, config.size) == (
        "6f52a751e2349abe7a76735eb09dc1875298c77ea2342ffd2fef79ff81b87f22",
        63_531_379,
        "141d612cc0a95ed7efc1ca936b845c2364967f2e9217c5dbfcf69fc4d6c65860",
        4_972,
    )
    assert german.model_sha256 == (
        "7e64762d8e5118bb578f2eea6207e1a35a8e0c30595010b666f983fc87bb7819"
    )


def test_every_voice_is_for_a_language_lexiflux_knows() -> None:
    import json  # noqa: PLC0415
    from importlib.resources import files  # noqa: PLC0415

    known = {
        entry["id"]
        for entry in json.loads(
            files("lexiflux.resources").joinpath("google_translate_languages.json").read_text(),
        )["languages"]
    }
    assert len(LEARNING_LANGUAGES) == 55
    assert set(LEARNING_LANGUAGES) <= known
    assert {"en", "de", "fr", "sr", "zh-CN"} <= set(PINNED_VOICES)
    assert "am" not in PINNED_VOICES


def test_an_incomplete_runtime_folder_is_reported_instead_of_replaced(tmp_path: Path) -> None:
    (tmp_path / "data" / "piper-1.8.0").mkdir(parents=True)
    sources = FakeSources()
    subject = provisioner(tmp_path, tmp_path / "data" / "piper-voice.json", sources)
    with pytest.raises(RuntimeError, match="is incomplete; remove it"):
        provide(subject, "en")
    assert sources.fetched == []


def fake_german_voice() -> tuple[PinnedVoice, dict[str, bytes]]:
    model = b"de model"
    config = json.dumps({"language": {"code": "de_DE"}, "audio": {"sample_rate": 22_050}})
    pinned = PinnedVoice(
        language="German",
        name="de_DE-test",
        folder="test",
        revision="v1.0.0",
        source="de",
        locale="de-DE",
        model_sha256=hashlib.sha256(model).hexdigest(),
        model_size=len(model),
        config_sha256=hashlib.sha256(config.encode()).hexdigest(),
        config_size=len(config),
    )
    return pinned, {"de_DE-test.onnx": model, "de_DE-test.onnx.json": config.encode()}


def test_a_failed_download_is_retryable_while_the_other_language_keeps_working(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pinned, files = fake_german_voice()
    monkeypatch.setitem(voice_provisioning.PINNED_VOICES, "de", pinned)
    attempts: list[str] = []

    def downloader(file: PinnedFile, destination: Path) -> None:
        attempts.append(file.url)
        if len(attempts) == 1:
            raise DownloadError(f"Could not download {file.url}: timed out")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(files[destination.name])

    voice_file = voice_setup(tmp_path, languages=("en",))
    subject = provisioner(tmp_path, voice_file, FakeSources())
    subject.downloader = downloader
    speech = PiperSpeech(voice_file, timeout=30, provisioner=subject)

    async def speak(language: str) -> bytes:
        return await (await speech.provide_voice(language))("Tisch")

    with pytest.raises(DownloadError, match="Could not download"):
        run_async(speak("de"))
    assert run_async(speak("en")).startswith(b"RIFF")
    assert run_async(speak("de")).startswith(b"RIFF")
    assert (
        json.loads(voice_file.read_text(encoding="utf-8"))["voices"]["de"]["voice"] == "de_DE-test"
    )


def test_phrase_gyms_own_folder_is_found_without_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "phrase-gym"
    monkeypatch.setattr(paths, "phrase_gym_dir", lambda: folder)
    assert paths.shared_cache_dir() is None
    assert paths.shared_data_dir() is None

    (folder / "models").mkdir(parents=True)
    assert paths.shared_cache_dir() == folder / "models"
    assert paths.shared_data_dir() == folder

    monkeypatch.setenv(paths.SHARED_CACHE_ENV, str(tmp_path / "elsewhere"))
    assert paths.shared_cache_dir() == tmp_path / "elsewhere"
