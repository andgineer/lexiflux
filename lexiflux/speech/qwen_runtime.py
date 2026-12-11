import json
import os
import platform
import sys
import tempfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from lexiflux.speech import paths, private_python
from lexiflux.speech.bounded_process import OutputLimitError, ProcessResult, run_bounded
from lexiflux.speech.paths import runtime_python, speech_data_dir
from lexiflux.speech.voice_download import PinnedFile, download

MLX_AUDIO_VERSION = "0.5.9"
MANIFEST = Path(__file__).with_name("qwen_wheels.json")
RUNTIME_FOLDER = f"qwen-mlx-audio-{MLX_AUDIO_VERSION}"
INSTALL_TIMEOUT = 300
CHECK_TIMEOUT = 30
OUTPUT_LIMIT = 64 * 1024
MIN_MACOS_MAJOR = 14
# --isolated ignores PIP_NO_CACHE_DIR, so only the option keeps pip's user cache unwritten.
PIP = [
    "-I",
    "-m",
    "pip",
    "--isolated",
    "--disable-pip-version-check",
    "--no-input",
    "--no-cache-dir",
]


def supports_qwen() -> bool:
    macos_major = platform.mac_ver()[0].partition(".")[0]
    # The runtime runs on lexiflux's private 3.13, so lexiflux's own Python version does not matter.
    return (
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and macos_major.isdecimal()
        and int(macos_major) >= MIN_MACOS_MAJOR
    )


async def _run(program: Path, args: list[str], cwd: Path, timeout: float) -> ProcessResult:
    return await run_bounded(
        program,
        args,
        cwd=cwd,
        environment={"PATH": os.defpath, "LANG": "C.UTF-8", "TMPDIR": str(paths.speech_temp_dir())},
        timeout=timeout,
        stdout_limit=OUTPUT_LIMIT,
        stderr_limit=OUTPUT_LIMIT,
    )


async def _step(program: Path, args: list[str], cwd: Path) -> None:
    try:
        result = await _run(program, args, cwd, INSTALL_TIMEOUT)
    except TimeoutError as error:
        raise RuntimeError("Qwen runtime installation timed out. Retry the card.") from error
    except OutputLimitError as error:
        raise RuntimeError(
            "Qwen runtime installation exceeded its diagnostic output limit.",
        ) from error
    except OSError as error:
        detail = error.strerror or str(error) or type(error).__name__
        raise RuntimeError(f"Qwen could not run its runtime installer. {detail}") from error
    if result.returncode:
        detail = (result.stderr or result.stdout).decode(errors="replace").strip()[-400:]
        detail = detail or f"Installer exited with status {result.returncode}."
        raise RuntimeError(f"Installing the Qwen speech runtime failed. {detail}")


async def _verify(directory: Path, versions: dict[str, str]) -> Path:
    executable = runtime_python(directory)
    check = (
        "import importlib.metadata as metadata, json, sys; "
        "expected = json.loads(sys.argv[1]); "
        "assert all(metadata.version(n) == v for n, v in expected.items()); "
        "import mlx.core as mx; "
        "from mlx_audio.tts.utils import load_model; "
        "assert mx.is_available(mx.gpu)"
    )
    with suppress(OSError, RuntimeError):
        result = await _run(
            executable,
            ["-I", "-c", check, json.dumps(versions)],
            directory,
            CHECK_TIMEOUT,
        )
        if not result.returncode:
            return executable
    raise RuntimeError(
        f"Qwen could not verify its MLX speech runtime in {directory}. "
        "Check macOS and Apple silicon support or remove an existing runtime folder and retry.",
    )


def _shared_runtime() -> Path | None:
    shared = paths.shared_data_dir()
    return shared / RUNTIME_FOLDER if shared is not None else None


@dataclass
class QwenRuntime:
    directory: Path = field(default_factory=lambda: speech_data_dir() / RUNTIME_FOLDER)
    manifest: Path = MANIFEST
    fetch: Callable[[PinnedFile, Path], None] = download
    # phrase-gym's runtime, used in place when it passes the check; never created or changed.
    shared: Path | None = field(default_factory=lambda: _shared_runtime())

    async def provide(self) -> Path:
        wheels = json.loads(self.manifest.read_text(encoding="utf-8"))
        versions = {name: item["version"] for name, item in wheels.items()}
        if self.shared is not None and self.shared.is_dir():
            with suppress(RuntimeError):
                return await _verify(self.shared, versions)
        if self.directory.exists():
            return await _verify(self.directory, versions)

        print("Coach is installing its Qwen speech runtime once.", flush=True)
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=self.directory.parent,
            prefix=".qwen-runtime-",
        ) as temp:
            root = Path(temp)
            staging = root / "runtime"
            local_wheels = []
            for item in wheels.values():
                url = item["url"]
                path = root / url.rsplit("/", 1)[1]
                self.fetch(PinnedFile(url, item["sha256"], item["size"]), path)
                local_wheels.append(str(path))
            await _step(
                await private_python.speech_python(),
                ["-I", "-m", "venv", str(staging)],
                root,
            )
            executable = runtime_python(staging)
            await _step(
                executable,
                [*PIP, "install", "--no-index", "--no-deps", "--only-binary=:all:", *local_wheels],
                root,
            )
            await _step(executable, [*PIP, "check"], root)
            await _verify(staging, versions)
            try:
                staging.rename(self.directory)
            except OSError:
                if not self.directory.is_dir():
                    raise
                return await _verify(self.directory, versions)
        return runtime_python(self.directory)
