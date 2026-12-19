import hashlib
import json
from pathlib import Path

import allure
import pytest

from lexiflux.speech import styletts_runtime
from lexiflux.speech.bounded_process import ProcessResult
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.styletts_model import StyleTTSModel
from lexiflux.speech.styletts_runtime import StyleTTSRuntime
from lexiflux.speech.voice_download import DownloadError, PinnedFile
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

MODEL_FILES = {"config.json": b"config", "speech_tokenizer/model.safetensors": b"weights"}


def pinned(content: bytes) -> dict[str, int | str]:
    return {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}


@pytest.fixture
def model(tmp_path: Path) -> StyleTTSModel:
    manifest = tmp_path / "model.json"
    manifest.write_text(
        json.dumps({name: pinned(content) for name, content in MODEL_FILES.items()}),
        encoding="utf-8",
    )
    return StyleTTSModel(tmp_path / "model", manifest)


def test_model_is_verified_and_only_activated_when_complete(model: StyleTTSModel) -> None:
    fetched: list[str] = []

    def download(file: PinnedFile, destination: Path) -> None:
        assert not model.directory.exists()
        name = file.url.split("/resolve/", 1)[1].split("/", 1)[1]
        fetched.append(name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(MODEL_FILES[name])

    model.fetch = download
    assert model.provide() == model.directory
    assert model.provide() == model.directory
    assert fetched == list(MODEL_FILES)
    assert not list(model.directory.parent.glob(".styletts-*"))


def test_model_download_failure_leaves_no_partial_cache(model: StyleTTSModel) -> None:
    def failed_download(_file: PinnedFile, destination: Path) -> None:
        destination.write_bytes(b"unfinished")
        raise DownloadError("download dropped")

    model.fetch = failed_download
    with pytest.raises(DownloadError, match="download dropped"):
        model.provide()
    assert not model.directory.exists()
    assert not list(model.directory.parent.glob(".styletts-*"))


@pytest.mark.parametrize("corruption", ["same size", "truncated", "additional weights", "symlink"])
def test_unverified_cached_weights_are_downloaded_again(
    model: StyleTTSModel, corruption: str
) -> None:
    for name, data in MODEL_FILES.items():
        path = model.directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    config = model.directory / "config.json"
    if corruption == "same size":
        config.write_bytes(b"tamper")
    elif corruption == "truncated":
        config.write_bytes(b"confi")
    elif corruption == "additional weights":
        (model.directory / "other.safetensors").touch()
    else:
        external = model.directory.parent / "symlinked.json"
        config.rename(external)
        config.symlink_to(external)

    def download(file: PinnedFile, destination: Path) -> None:
        name = file.url.split("/resolve/", 1)[1].split("/", 1)[1]
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(MODEL_FILES[name])

    model.fetch = download
    assert model.provide() == model.directory
    assert config.read_bytes() == MODEL_FILES["config.json"] and not config.is_symlink()
    assert not (model.directory / "other.safetensors").exists()


@pytest.fixture
def runtime(tmp_path: Path) -> StyleTTSRuntime:
    manifest = tmp_path / "runtime.json"
    manifest.write_text(
        json.dumps(
            {
                "torch": {
                    "version": "2.15.0",
                    "url": "https://example.test/torch.whl",
                    **pinned(b"wheel"),
                },
            }
        ),
        encoding="utf-8",
    )

    def copy(file: PinnedFile, destination: Path) -> None:
        assert file.size == 5
        destination.write_bytes(b"wheel")

    return StyleTTSRuntime(tmp_path / "runtime", manifest, copy)


def test_install_verifies_before_activation_and_then_reuses_the_runtime(
    runtime: StyleTTSRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = []

    async def launch(executable: Path, args: list[str], *, cwd: Path, **_kwargs) -> ProcessResult:
        commands.append(args)
        if "venv" in args:
            binary = runtime_python(Path(args[-1]))
            binary.parent.mkdir(parents=True)
            binary.touch()
        if "install" in args:
            assert "--no-index" in args and "--no-deps" in args
            assert Path(args[-1]).read_bytes() == b"wheel"
        if "-c" in args:
            assert json.loads(args[-1]) == {"torch": "2.15.0"}
            assert executable.is_file()
            assert cwd == executable.parent.parent
        return ProcessResult(0, b"", b"")

    monkeypatch.setattr(styletts_runtime, "run_bounded", launch)
    assert run_async(runtime.provide()) == runtime_python(runtime.directory)
    assert len(commands) == 4
    assert "check" in commands[2] and "-c" in commands[3]
    assert run_async(runtime.provide()) == runtime_python(runtime.directory)
    assert len(commands) == 5 and "-c" in commands[4]


@pytest.mark.parametrize("cached", [False, True])
def test_a_wrong_runtime_cannot_activate(
    runtime: StyleTTSRuntime, monkeypatch: pytest.MonkeyPatch, cached: bool
) -> None:
    if cached:
        runtime.directory.mkdir()

    async def launch(_executable: Path, args: list[str], **_kwargs) -> ProcessResult:
        return ProcessResult(int("-c" in args), b"", b"")

    monkeypatch.setattr(styletts_runtime, "run_bounded", launch)
    with pytest.raises(RuntimeError, match="runtime verification failed"):
        run_async(runtime.provide())
    assert runtime.directory.exists() == cached
    assert not list(runtime.directory.parent.glob(".styletts-runtime-*"))


@pytest.mark.parametrize("kind", ["corrupt", "timeout", "failed"])
def test_runtime_failure_does_not_activate_and_retry_can_recover(runtime, monkeypatch, kind):
    original = runtime.fetch
    if kind == "corrupt":
        runtime.fetch = lambda _pin, path: path.write_bytes(b"wrong")

    async def fail(*args, **kwargs):
        if kind == "timeout":
            raise TimeoutError
        return ProcessResult(1, b"", b"installer failed")

    monkeypatch.setattr(styletts_runtime, "run_bounded", fail)
    with pytest.raises(RuntimeError):
        run_async(runtime.provide())
    assert not runtime.directory.exists()
    assert not list(runtime.directory.parent.glob(".styletts-runtime-*"))
    runtime.fetch = original

    async def succeed(_executable, args, **kwargs):
        if "venv" in args:
            executable = runtime_python(Path(args[-1]))
            executable.parent.mkdir(parents=True)
            executable.touch()
        return ProcessResult(0, b"", b"")

    monkeypatch.setattr(styletts_runtime, "run_bounded", succeed)
    assert run_async(runtime.provide()).is_file()


def test_phrase_gyms_verified_copies_are_used_in_place(
    model: StyleTTSModel, runtime: StyleTTSRuntime, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name, data in MODEL_FILES.items():
        path = tmp_path / "shared-model" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (tmp_path / "shared-runtime").mkdir()
    model.shared = tmp_path / "shared-model"
    runtime.shared = tmp_path / "shared-runtime"

    def refuse(file: PinnedFile, _destination: Path) -> None:
        raise AssertionError(f"downloaded {file.url}")

    async def verified(*_args, **_kwargs) -> ProcessResult:
        return ProcessResult(0, b"", b"")

    model.fetch = runtime.fetch = refuse
    monkeypatch.setattr(styletts_runtime, "run_bounded", verified)
    assert model.provide() == model.shared
    assert run_async(runtime.provide()) == runtime_python(runtime.shared)
    assert not model.directory.exists() and not runtime.directory.exists()
