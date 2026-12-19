import hashlib
import json
from pathlib import Path

import allure
import pytest

from lexiflux.speech import qwen_runtime, speech_platform
from lexiflux.speech.bounded_process import ProcessResult
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.qwen_model import QwenModel
from lexiflux.speech.qwen_runtime import QwenRuntime
from lexiflux.speech.voice_download import DownloadError, PinnedFile
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

MODEL_FILES = {"config.json": b"config", "speech_tokenizer/model.safetensors": b"weights"}


def pinned(content: bytes) -> dict[str, int | str]:
    return {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}


@pytest.fixture
def model(tmp_path: Path) -> QwenModel:
    manifest = tmp_path / "model.json"
    manifest.write_text(
        json.dumps({name: pinned(content) for name, content in MODEL_FILES.items()}),
        encoding="utf-8",
    )
    return QwenModel(tmp_path / "model", manifest)


def test_model_is_verified_and_only_activated_when_complete(model: QwenModel) -> None:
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
    assert not list(model.directory.parent.glob(".qwen-*"))


def test_model_download_failure_leaves_no_partial_cache(model: QwenModel) -> None:
    def failed_download(_file: PinnedFile, destination: Path) -> None:
        destination.write_bytes(b"unfinished")
        raise DownloadError("download dropped")

    model.fetch = failed_download
    with pytest.raises(DownloadError, match="download dropped"):
        model.provide()
    assert not model.directory.exists()
    assert not list(model.directory.parent.glob(".qwen-*"))


@pytest.mark.parametrize("corruption", ["same size", "truncated", "additional weights", "symlink"])
def test_unverified_cached_weights_are_rejected_without_loading(
    model: QwenModel, corruption: str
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
    with pytest.raises(RuntimeError, match="model files failed verification"):
        model.provide()


@pytest.fixture
def runtime(tmp_path: Path) -> QwenRuntime:
    manifest = tmp_path / "runtime.json"
    manifest.write_text(
        json.dumps(
            {
                "mlx_audio": {
                    "version": "0.5.9",
                    "url": "https://example.test/mlx_audio.whl",
                    **pinned(b"wheel"),
                },
            }
        ),
        encoding="utf-8",
    )

    def copy(file: PinnedFile, destination: Path) -> None:
        assert file.size == 5
        destination.write_bytes(b"wheel")

    return QwenRuntime(tmp_path / "runtime", manifest, copy)


def test_install_verifies_before_activation_and_then_reuses_the_runtime(
    runtime: QwenRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = []

    async def launch(
        executable: Path, args: list[str], cwd: Path, _timeout: float
    ) -> ProcessResult:
        commands.append(args)
        if "venv" in args:
            binary = runtime_python(Path(args[-1]))
            binary.parent.mkdir(parents=True)
            binary.touch()
        if "install" in args:
            assert "--no-index" in args and "--no-deps" in args
            assert Path(args[-1]).read_bytes() == b"wheel"
        if "-c" in args:
            assert json.loads(args[-1]) == {"mlx_audio": "0.5.9"}
            assert executable.is_file()
            assert cwd == executable.parent.parent
        return ProcessResult(0, b"", b"")

    monkeypatch.setattr(qwen_runtime, "_run", launch)
    assert run_async(runtime.provide()) == runtime_python(runtime.directory)
    assert len(commands) == 4
    assert "check" in commands[2] and "-c" in commands[3]
    assert run_async(runtime.provide()) == runtime_python(runtime.directory)
    assert len(commands) == 5 and "-c" in commands[4]


@pytest.mark.parametrize("cached", [False, True])
def test_a_wrong_runtime_cannot_activate(
    runtime: QwenRuntime, monkeypatch: pytest.MonkeyPatch, cached: bool
) -> None:
    if cached:
        runtime.directory.mkdir()

    async def launch(
        _executable: Path, args: list[str], _cwd: Path, _timeout: float
    ) -> ProcessResult:
        return ProcessResult(int("-c" in args), b"", b"")

    monkeypatch.setattr(qwen_runtime, "_run", launch)
    with pytest.raises(RuntimeError, match="could not verify its MLX speech runtime"):
        run_async(runtime.provide())
    assert runtime.directory.exists() == cached
    assert not list(runtime.directory.parent.glob(".qwen-runtime-*"))


@pytest.mark.parametrize(
    ("system", "arch", "version", "supported"),
    [
        ("darwin", "arm64", "14.0", True),
        ("darwin", "arm64", "13.7", False),
        ("darwin", "x86_64", "15.1", False),
        ("linux", "arm64", "", False),
    ],
)
def test_qwen_needs_native_apple_silicon(
    system: str, arch: str, version: str, supported: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_platform.sys, "platform", system)
    monkeypatch.setattr(speech_platform.platform, "machine", lambda: arch)
    monkeypatch.setattr(speech_platform.platform, "mac_ver", lambda: (version, ("", "", ""), arch))
    assert speech_platform.supports_native_speech() is supported
