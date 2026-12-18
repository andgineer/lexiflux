import os
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from lexiflux.speech import paths, private_python
from lexiflux.speech.bounded_process import OutputLimitError, ProcessResult, run_bounded
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.piper_wheels import WHEEL_HASHES

PIPER_VERSION = "1.8.0"
PACKAGES = tuple(WHEEL_HASHES)
PYPI = "https://pypi.org/simple/"
VENV_TIMEOUT = 300.0
INSTALL_TIMEOUT = 900.0
OUTPUT_LIMIT = 1024 * 1024
# espeak-ng truncates its data path at 160 bytes, and Piper keeps that data inside the package.
ESPEAK_PATH_LIMIT = 159

Runner = Callable[[Path, list[str], Path, float], Awaitable[ProcessResult]]


class RuntimeInstallError(RuntimeError):
    pass


def espeak_data(root: Path) -> Path:
    if sys.platform == "win32":
        return root / "Lib/site-packages/piper/espeak-ng-data"
    major, minor = private_python.PYTHON_VERSION
    version = f"python{major}.{minor}"
    return root / "lib" / version / "site-packages/piper/espeak-ng-data"


async def run_step(program: Path, arguments: list[str], cwd: Path, timeout: float) -> ProcessResult:
    # pip runs isolated against a fixed index, so only the learner's proxy variables still apply.
    return await run_bounded(
        program,
        arguments,
        cwd=cwd,
        environment={**os.environ, "TMPDIR": str(paths.speech_temp_dir())},
        timeout=timeout,
        stdout_limit=OUTPUT_LIMIT,
        stderr_limit=OUTPUT_LIMIT,
    )


async def _step(  # noqa: PLR0913
    run: Runner,
    program: Path,
    arguments: list[str],
    cwd: Path,
    timeout: float,
    label: str,
) -> None:
    try:
        result = await run(program, arguments, cwd, timeout)
    except (TimeoutError, OutputLimitError, OSError) as error:
        raise RuntimeInstallError(f"Installing the {label} runtime failed: {error}") from error
    if result.returncode:
        detail = (result.stderr or result.stdout).decode(errors="replace").strip()[-400:]
        raise RuntimeInstallError(f"Installing the {label} runtime failed: {detail}")


async def install_runtime(
    target: Path,
    base_python: Path | None = None,
    run: Runner = run_step,
) -> Path:
    if len(os.fsencode(espeak_data(target))) > ESPEAK_PATH_LIMIT:
        raise RuntimeInstallError(
            f"The Piper runtime folder {target} is too long for Piper's espeak-ng; "
            "set up Piper by hand in a shorter folder (see the Coach voices guide)",
        )
    return await install_pinned_runtime(target, WHEEL_HASHES, "Piper", base_python, run)


async def install_pinned_runtime(
    target: Path,
    wheels: dict[str, tuple[str, ...]],
    label: str,
    base_python: Path | None = None,
    run: Runner = run_step,
) -> Path:
    """A venv of the private Python with exactly these hash-pinned PyPI wheels."""
    if base_python is None:
        base_python = await private_python.speech_python()
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=target.parent, prefix=f".{target.name}-"))
    try:
        await _step(
            run,
            base_python,
            ["-I", "-m", "venv", str(staging)],
            target.parent,
            VENV_TIMEOUT,
            label,
        )
        python = runtime_python(staging)
        requirements = staging / "pinned-requirements.txt"
        requirements.write_text(pinned_requirements(wheels), encoding="utf-8")
        # Isolated pip ignores the learner's index settings, so only PyPI's hashed wheels install.
        # --isolated ignores PIP_NO_CACHE_DIR, so only the option keeps pip's user cache unwritten.
        pip = [
            "-I",
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
        ]
        install = [
            *pip,
            "install",
            "--index-url",
            PYPI,
            "--no-deps",
            "--only-binary=:all:",
            "--require-hashes",
            "--requirement",
            str(requirements),
        ]
        await _step(run, python, install, staging, INSTALL_TIMEOUT, label)
        await _step(run, python, [*pip, "check"], staging, VENV_TIMEOUT, label)
        _move_into_place(staging, target, label)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return runtime_python(target)


def pinned_requirements(wheels: dict[str, tuple[str, ...]] = WHEEL_HASHES) -> str:
    return "".join(
        f"{package} {' '.join(f'--hash=sha256:{digest}' for digest in digests)}\n"
        for package, digests in wheels.items()
    )


def _move_into_place(staging: Path, target: Path, label: str) -> None:
    try:
        staging.rename(target)
    except OSError as error:
        # Another Coach finished the same install first; its complete runtime serves both.
        if not runtime_python(target).is_file():
            raise RuntimeInstallError(
                f"Could not move the {label} runtime into {target}",
            ) from error
