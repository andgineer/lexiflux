"""phrase-gym's folders as read-only sources, the private Python and the runtimes' environment."""

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

import allure
import pytest

from lexiflux.speech import paths, piper_runtime, piper_speech, private_python, qwen_runtime
from lexiflux.speech.bounded_process import ProcessResult, run_bounded
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.piper_runtime import install_runtime
from lexiflux.speech.piper_speech import PiperSpeech
from lexiflux.speech.private_python import speech_python as real_speech_python
from lexiflux.speech.qwen_model import REVISION, QwenModel
from lexiflux.speech.qwen_runtime import RUNTIME_FOLDER, QwenRuntime
from lexiflux.speech.voice_file import configured_voice_file
from lexiflux.speech.voice_provisioning import VoiceProvisioner
from tests.executables import python_program
from tests.speech_fakes import (
    FakeInstaller,
    FakeSources,
    piper_program,
    put_voices,
    small_pins,
    snapshot,
)
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

MODEL_FILES = {"config.json": b"config", "model.safetensors": b"weights"}


@pytest.fixture
def content(monkeypatch) -> dict[str, bytes]:
    return small_pins(monkeypatch)


@pytest.fixture
def shared(tmp_path, monkeypatch, content) -> tuple[Path, Path]:
    """phrase-gym's cache and data folders with a verified model, voices and runtimes."""
    cache, data = tmp_path / "pg-cache", tmp_path / "pg-data"
    put_voices(cache, content, ("en", "de"))
    model = cache / f"qwen-{REVISION}"
    for name, data_bytes in MODEL_FILES.items():
        (model / name).parent.mkdir(parents=True, exist_ok=True)
        (model / name).write_bytes(data_bytes)
    piper_program(runtime_python(data / "piper-1.8.0"))
    python_program(runtime_python(data / RUNTIME_FOLDER), "")
    monkeypatch.setenv(paths.SHARED_CACHE_ENV, str(cache))
    monkeypatch.setenv(paths.SHARED_DATA_ENV, str(data))
    return cache, data


@pytest.fixture
def manifest(tmp_path) -> Path:
    path = tmp_path / "model.json"
    path.write_text(
        json.dumps(
            {
                name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                for name, data in MODEL_FILES.items()
            },
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def runtime_manifest(tmp_path) -> Path:
    path = tmp_path / "runtime.json"
    wheel = {
        "version": "0.5.9",
        "url": "https://example.test/mlx_audio.whl",
        "size": 5,
        "sha256": hashlib.sha256(b"wheel").hexdigest(),
    }
    path.write_text(json.dumps({"mlx_audio": wheel}), encoding="utf-8")
    return path


def refuse_fetch(file, _destination):
    raise AssertionError(f"downloaded {file.url}")


def own() -> Path:
    return paths.SPEECH_HOME


def speak(provisioner: VoiceProvisioner, language: str) -> bytes:
    speech = PiperSpeech(provisioner.voice_file, timeout=30, provisioner=provisioner)

    async def run() -> bytes:
        return await (await speech.provide_voice(language))("Hand")

    return run_async(run())


def provisioner(sources=None, installer=None) -> VoiceProvisioner:
    return VoiceProvisioner(
        configured_voice_file(),
        installer=installer or FakeInstaller(),
        downloader=sources or refuse_fetch,
        announce=lambda _line: None,
    )


def test_a_shared_verified_model_and_voices_mean_nothing_is_downloaded(
    shared, manifest, runtime_manifest
):
    cache, data = shared
    installer = FakeInstaller()
    subject = provisioner(installer=installer)

    assert speak(subject, "en").startswith(b"RIFF")
    assert speak(subject, "de").startswith(b"RIFF")
    assert QwenModel(manifest=manifest, fetch=refuse_fetch).provide() == cache / f"qwen-{REVISION}"
    assert installer.targets == []
    document = json.loads(configured_voice_file().read_text(encoding="utf-8"))
    assert document["executable"] == str(runtime_python(data / "piper-1.8.0"))
    assert all(Path(voice["model"]).is_relative_to(cache) for voice in document["voices"].values())


def test_a_shared_file_failing_verification_is_left_alone_and_provisioned_into_speech(
    shared, manifest, content
):
    cache, _data = shared
    shared_model = next((cache / "voices" / "thorsten-medium").glob("*.onnx"))
    shared_model.write_bytes(b"x" * len(shared_model.read_bytes()))
    (cache / f"qwen-{REVISION}" / "config.json").write_bytes(b"tamper")
    before = snapshot(cache)
    sources = FakeSources(content)
    fetched: list[Path] = []

    def fetch(_file, destination: Path) -> None:
        fetched.append(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(MODEL_FILES[destination.name])

    assert speak(provisioner(sources), "de").startswith(b"RIFF")
    model = QwenModel(manifest=manifest, fetch=fetch).provide()

    assert model == own() / "cache" / f"qwen-{REVISION}"
    assert fetched
    assert sources.fetched
    assert all(path.is_relative_to(own() / "cache" / "voices") for path in sources.fetched)
    assert snapshot(cache) == before


def test_read_only_shared_folders_work_and_nothing_in_them_changes(
    shared, manifest, runtime_manifest, monkeypatch
):
    roots = shared
    before = [snapshot(root) for root in roots]
    verified = []

    async def verify(program, args, cwd, timeout):
        verified.append(program)
        return ProcessResult(0, b"", b"")

    monkeypatch.setattr(qwen_runtime, "_run", verify)
    for root in roots:
        for path in [root, *root.rglob("*")]:
            path.chmod(path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        subject = provisioner()
        assert speak(subject, "en").startswith(b"RIFF")
        assert speak(subject, "de").startswith(b"RIFF")
        assert QwenModel(manifest=manifest, fetch=refuse_fetch).provide().is_relative_to(roots[0])
        executable = run_async(QwenRuntime(manifest=runtime_manifest).provide())
        assert executable == runtime_python(roots[1] / RUNTIME_FOLDER)
        assert verified == [executable]
    finally:
        for root in roots:
            for path in [root, *root.rglob("*")]:
                path.chmod(path.stat().st_mode | stat.S_IWUSR)
    assert [snapshot(root) for root in roots] == before


def test_a_voice_file_pointing_at_a_removed_shared_runtime_and_voice_is_provisioned_again(
    shared, content
):
    cache, data = shared
    installer = FakeInstaller()
    sources = FakeSources(content)
    subject = provisioner(sources, installer)
    assert speak(subject, "de").startswith(b"RIFF")
    assert installer.targets == []

    shutil.rmtree(data / "piper-1.8.0")
    shutil.rmtree(cache / "voices")
    assert speak(subject, "de").startswith(b"RIFF")

    assert installer.targets == [own() / "data" / "piper-1.8.0"]
    document = json.loads(configured_voice_file().read_text(encoding="utf-8"))
    assert document["executable"] == str(runtime_python(own() / "data" / "piper-1.8.0"))
    assert Path(document["voices"]["de"]["model"]).is_relative_to(own() / "cache" / "voices")
    assert not (cache / "voices").exists()
    assert not (data / "piper-1.8.0").exists()


def test_shared_runtimes_are_used_without_building_anything(shared, runtime_manifest, monkeypatch):
    _cache, data = shared
    commands = []

    async def launch(program, args, cwd, timeout):
        commands.append((program, args))
        return ProcessResult(0, b"", b"")

    monkeypatch.setattr(qwen_runtime, "_run", launch)
    executable = run_async(QwenRuntime(manifest=runtime_manifest).provide())

    assert executable == runtime_python(data / RUNTIME_FOLDER)
    assert [args[:2] for _program, args in commands] == [["-I", "-c"]]
    assert not (own() / "data").exists()


def test_the_runtimes_are_built_from_the_private_python(tmp_path, runtime_manifest, monkeypatch):
    private = run_async(private_python.speech_python())
    piper_programs = []

    async def run(program, arguments, cwd, timeout):
        piper_programs.append(program)
        if arguments[2] == "venv":
            runtime_python(Path(arguments[3])).parent.mkdir(parents=True)
            runtime_python(Path(arguments[3])).write_text("", encoding="utf-8")
        return ProcessResult(0, b"", b"")

    run_async(install_runtime(tmp_path / "piper" / "piper-1.8.0", run=run))
    assert piper_programs[0] == private

    qwen_programs = []

    async def launch(program, args, cwd, timeout):
        qwen_programs.append(program)
        if "venv" in args:
            runtime_python(Path(args[-1])).parent.mkdir(parents=True)
            runtime_python(Path(args[-1])).touch()
        return ProcessResult(0, b"", b"")

    monkeypatch.setattr(qwen_runtime, "_run", launch)

    def copy(_file, destination: Path) -> None:
        destination.write_bytes(b"wheel")

    run_async(QwenRuntime(tmp_path / "qwen", runtime_manifest, copy).provide())
    assert qwen_programs[0] == private


def test_piper_runs_with_onnxruntime_telemetry_off(tmp_path, monkeypatch, content):
    environments = []
    folders = []

    async def recording(program, arguments, *, environment, **kwargs):
        environments.append(environment)
        folders.append(kwargs["cwd"])
        return await run_bounded(program, arguments, environment=environment, **kwargs)

    monkeypatch.setattr(piper_speech, "run_bounded", recording)
    put_voices(tmp_path / "cache", content, ("de",))
    subject = VoiceProvisioner(
        tmp_path / "voice.json",
        tmp_path / "data" / "piper-1.8.0",
        tmp_path / "cache" / "voices",
        FakeInstaller(),
        refuse_fetch,
        lambda _line: None,
    )
    assert speak(subject, "de").startswith(b"RIFF")
    assert len(environments) == 2
    assert all(env["ORT_DISABLE_TELEMETRY"] == "1" for env in environments)
    assert all("HOME" not in env for env in environments)
    # The synthesis runs in a temporary folder inside lexiflux's own .speech.
    assert folders[1].parent == own() / "tmp"


def test_qwen_synthesizes_in_a_temporary_folder_inside_speech(tmp_path, monkeypatch):
    from lexiflux.speech import qwen_speech  # noqa: PLC0415
    from lexiflux.speech.qwen_speech import QwenSpeech  # noqa: PLC0415

    folders = []

    async def launch(_program, _args, *, cwd, **_kwargs):
        folders.append(cwd)
        return ProcessResult(0, b"\x01\x00" * 24, b"")

    monkeypatch.setattr(qwen_speech, "run_bounded", launch)
    run_async(
        QwenSpeech().synthesize(
            "hand", executable=tmp_path / "python", model=tmp_path / "model", language="en"
        ),
    )
    assert folders[0].parent == own() / "tmp"


# The private Python, with a fake uv that records how it was called.

FAKE_UV = """import json, os, pathlib, sys
log = pathlib.Path(sys.argv[0]).with_name("uv-calls.jsonl")
with log.open("a", encoding="utf-8") as file:
    file.write(json.dumps({"args": sys.argv[1:], "env": dict(os.environ)}) + "\\n")
installed = pathlib.Path(os.environ["UV_PYTHON_INSTALL_DIR"]) / "cpython-3.13" / "bin" / "python3.13"
if sys.argv[1:3] == ["python", "install"]:
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_text(pathlib.Path(sys.argv[0]).with_name("python").read_text())
    installed.chmod(0o755)
elif sys.argv[1:3] == ["python", "find"]:
    if not installed.exists():
        sys.stderr.write("No interpreter found")
        sys.exit(2)
    print(installed)
"""

FAKE_PYTHON = """import json, os, pathlib, sys, tempfile
if sys.argv[1:4] == ["-I", "-m", "venv"]:
    staging = pathlib.Path(sys.argv[4])
    python = staging / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(pathlib.Path(sys.argv[0]).read_text())
    python.chmod(0o755)
    descriptor, temporary = tempfile.mkstemp(prefix="venv-step-")
    os.close(descriptor)
    log = pathlib.Path(os.environ["FAKE_LOG"])
    log.write_text(json.dumps({
        "tmpdir": os.environ.get("TMPDIR"),
        "tmpdir_exists": os.path.isdir(os.environ.get("TMPDIR", "")),
        "temporary": temporary,
    }))
"""


@pytest.fixture
def fake_uv(tmp_path, monkeypatch) -> Path:
    tools = tmp_path / "tools"
    uv = python_program(tools / "uv", FAKE_UV)
    python_program(tools / "python", FAKE_PYTHON)
    monkeypatch.setattr(private_python, "uv_program", lambda: uv)
    monkeypatch.setattr(private_python, "speech_python", real_speech_python)
    return tools / "uv-calls.jsonl"


def calls(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("virtual_env", [False, True])
def test_the_private_python_is_installed_once_inside_speech(
    fake_uv, tmp_path, monkeypatch, virtual_env
):
    if virtual_env:
        monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "venv"))
    else:
        monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    python = run_async(private_python.speech_python())
    again = run_async(private_python.speech_python())

    install_dir = own() / "data" / "python"
    assert python == again == install_dir / "cpython-3.13" / "bin" / "python3.13"
    find, install, found, found_again = calls(fake_uv)
    assert find["args"] == found["args"] == found_again["args"]
    assert find["args"] == ["python", "find", "--managed-python", "--system", "--no-cache", "3.13"]
    assert install["args"] == [
        "python",
        "install",
        "3.13",
        "--no-bin",
        "--no-registry",
        "--no-cache",
    ]
    for call in (find, install):
        environment = call["env"]
        assert environment["UV_PYTHON_INSTALL_DIR"] == str(install_dir)
        assert environment["TMPDIR"] == str(own() / "tmp")
        seen = "VIRTUAL_ENV" in environment
        assert seen == virtual_env


def test_the_venv_step_runs_with_tmpdir_inside_speech(fake_uv, tmp_path, monkeypatch):
    log = tmp_path / "venv-step.json"
    monkeypatch.setenv("FAKE_LOG", str(log))

    async def run(program, arguments, cwd, timeout):
        if arguments[2] == "venv":
            return await piper_runtime.run_step(program, arguments, cwd, timeout)
        return ProcessResult(0, b"", b"")

    run_async(install_runtime(own() / "data" / "piper-1.8.0", run=run))

    step = json.loads(log.read_text(encoding="utf-8"))
    assert step["tmpdir"] == str(own() / "tmp")
    assert step["tmpdir_exists"]
    assert Path(step["temporary"]).parent == own() / "tmp"
    os.unlink(step["temporary"])
