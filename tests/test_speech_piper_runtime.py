from pathlib import Path

import allure
import pytest

from lexiflux.speech import piper_runtime
from lexiflux.speech.bounded_process import ProcessResult
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.piper_runtime import (
    PACKAGES,
    RuntimeInstallError,
    install_runtime,
)
from tests.speech_fakes import run_async

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

BASE = Path("/opt/python3.13")


class FakeRunner:
    def __init__(self, fail_on: str | None = None, error: BaseException | None = None):
        self.calls: list[tuple[Path, list[str]]] = []
        self.fail_on = fail_on
        self.error = error
        self.requirements = ""
        self.during_check: Path | None = None

    async def __call__(
        self, program: Path, arguments: list[str], _cwd: Path, _timeout: float
    ) -> ProcessResult:
        self.calls.append((program, arguments))
        if self.fail_on in arguments:
            if self.error:
                raise self.error
            return ProcessResult(1, b"", b"ERROR: No matching distribution for onnxruntime")
        if "--requirement" in arguments:
            self.requirements = Path(arguments[arguments.index("--requirement") + 1]).read_text(
                encoding="utf-8"
            )
        if "check" in arguments and self.during_check:
            other = runtime_python(self.during_check)
            other.parent.mkdir(parents=True)
            other.write_text("other Coach", encoding="utf-8")
        if arguments[2] == "venv":
            python = runtime_python(Path(arguments[3]))
            python.parent.mkdir(parents=True)
            python.write_text("", encoding="utf-8")
        return ProcessResult(0, b"", b"")


def install(target: Path, runner: FakeRunner) -> Path:
    return run_async(install_runtime(target, BASE, runner))


def test_the_pinned_runtime_is_built_aside_and_renamed_into_place(tmp_path: Path) -> None:
    runner = FakeRunner()
    target = tmp_path / "piper-1.8.0"
    assert install(target, runner) == runtime_python(target)
    assert runtime_python(target).is_file()
    assert [path.name for path in tmp_path.iterdir()] == ["piper-1.8.0"]
    (venv, venv_args), (python, install_args), (_, check_args) = runner.calls
    assert venv == BASE
    assert venv_args[:3] == ["-I", "-m", "venv"]
    assert python == runtime_python(Path(venv_args[3]))
    assert install_args[:8] == [
        "-I",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "--no-input",
        "--no-cache-dir",
        "install",
    ]
    assert install_args[8:14] == [
        "--index-url",
        "https://pypi.org/simple/",
        "--no-deps",
        "--only-binary=:all:",
        "--require-hashes",
        "--requirement",
    ]
    lines = runner.requirements.splitlines()
    assert [line.split()[0] for line in lines] == list(PACKAGES)
    assert "piper-tts==1.8.0" in PACKAGES
    assert all(line.count("--hash=sha256:") >= 1 for line in lines)
    assert (
        "--hash=sha256:0ba02a44acb6203040354d9a1f160e3f37a43feac7bb05caa3e0ea545efed505"
        in runner.requirements
    )
    assert check_args[-1] == "check"
    assert "--no-cache-dir" in check_args


@pytest.mark.parametrize(
    ("fail_on", "error", "message"),
    [
        ("install", None, "No matching distribution"),
        ("check", TimeoutError("slow"), "slow"),
    ],
)
def test_a_failed_install_leaves_nothing_behind(
    tmp_path: Path, fail_on: str, error: BaseException | None, message: str
) -> None:
    target = tmp_path / "piper-1.8.0"
    with pytest.raises(RuntimeInstallError, match=message):
        install(target, FakeRunner(fail_on, error))
    assert list(tmp_path.iterdir()) == []


def test_a_runtime_folder_too_long_for_espeak_is_refused_before_installing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(piper_runtime, "ESPEAK_PATH_LIMIT", 159)
    runner = FakeRunner()
    target = Path("/Users") / ("x" * 80) / "Library/Application Support/piper-1.8.0"
    with pytest.raises(RuntimeInstallError, match="too long for Piper's espeak-ng"):
        install(target, runner)
    assert runner.calls == []


def test_a_runtime_another_coach_finished_first_is_used(tmp_path: Path) -> None:
    runner = FakeRunner()
    target = tmp_path / "piper-1.8.0"
    runner.during_check = target
    assert install(target, runner) == runtime_python(target)
    assert runtime_python(target).read_text(encoding="utf-8") == "other Coach"
    assert [path.name for path in tmp_path.iterdir()] == ["piper-1.8.0"]


def test_a_blocked_rename_without_a_runtime_is_reported(tmp_path: Path) -> None:
    target = tmp_path / "piper-1.8.0"
    (target / "unrelated").mkdir(parents=True)
    with pytest.raises(RuntimeInstallError, match="Could not move the Piper runtime"):
        install(target, FakeRunner())
    assert [path.name for path in tmp_path.iterdir()] == ["piper-1.8.0"]
