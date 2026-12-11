import os
from pathlib import Path

import uv

from lexiflux.speech import paths
from lexiflux.speech.bounded_process import OutputLimitError, ProcessResult, run_bounded

# phrase-gym's pinned speech wheels are for CPython 3.13, whatever lexiflux itself runs on.
PYTHON_VERSION = (3, 13)
VERSION = f"{PYTHON_VERSION[0]}.{PYTHON_VERSION[1]}"
FIND_TIMEOUT = 60.0
INSTALL_TIMEOUT = 900.0
OUTPUT_LIMIT = 64 * 1024
# --system: else uv returns an active or nearby virtualenv; --no-cache: else it writes ~/.cache/uv.
FIND = ["python", "find", "--managed-python", "--system", "--no-cache", VERSION]
# --no-bin: no python3.13 link in ~/.local/bin; --no-registry: nothing in the Windows registry.
INSTALL = ["python", "install", VERSION, "--no-bin", "--no-registry", "--no-cache"]


class PrivatePythonError(RuntimeError):
    pass


def uv_program() -> Path:
    # The uv of lexiflux's own dependency, never one found on PATH.
    return Path(uv.find_uv_bin())


def install_dir() -> Path:
    return paths.speech_data_dir() / "python"


async def _uv(arguments: list[str], timeout: float) -> ProcessResult:
    temp = paths.speech_temp_dir()
    environment = {
        **os.environ,
        "UV_PYTHON_INSTALL_DIR": str(install_dir()),
        "TMPDIR": str(temp),
    }
    try:
        return await run_bounded(
            uv_program(),
            arguments,
            cwd=temp,
            environment=environment,
            timeout=timeout,
            stdout_limit=OUTPUT_LIMIT,
            stderr_limit=OUTPUT_LIMIT,
        )
    except (TimeoutError, OutputLimitError, OSError) as error:
        raise PrivatePythonError(f"uv could not provide Python {VERSION}: {error}") from error


async def _find() -> Path | None:
    result = await _uv(FIND, FIND_TIMEOUT)
    found = result.stdout.decode(errors="replace").strip()
    if result.returncode or not found:
        return None
    return Path(found)


async def speech_python() -> Path:
    """The private CPython 3.13 the speech runtimes are built from, installed on first need."""
    found = await _find()
    if found is not None:
        return found
    print(f"lexiflux is installing its private Python {VERSION} for speech once.", flush=True)
    result = await _uv(INSTALL, INSTALL_TIMEOUT)
    if result.returncode:
        detail = (result.stderr or result.stdout).decode(errors="replace").strip()[-400:]
        raise PrivatePythonError(f"uv could not install Python {VERSION}: {detail}")
    found = await _find()
    if found is None:
        raise PrivatePythonError(f"uv installed Python {VERSION} but cannot find it")
    return found
