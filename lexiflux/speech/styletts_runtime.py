import json
import os
import tempfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from lexiflux.speech import paths, private_python
from lexiflux.speech.bounded_process import OutputLimitError, run_bounded
from lexiflux.speech.paths import runtime_python, speech_data_dir
from lexiflux.speech.qwen_runtime import PIP
from lexiflux.speech.voice_download import PinnedFile, download, verified_file

MANIFEST = Path(__file__).with_name("styletts_wheels.json")
RUNTIME_FOLDER = "styletts2-serbian-1"


async def _step(program: Path, args: list[str], cwd: Path) -> None:
    try:
        result = await run_bounded(
            program,
            args,
            cwd=cwd,
            environment={
                "PATH": os.defpath,
                "LANG": "C.UTF-8",
                "HOME": str(paths.speech_temp_dir()),
                "TMPDIR": str(paths.speech_temp_dir()),
            },
            timeout=900,
            stdout_limit=64 * 1024,
            stderr_limit=64 * 1024,
        )
    except (OSError, TimeoutError, OutputLimitError) as error:
        raise RuntimeError(
            "StyleTTS2 runtime setup failed. Check disk/network access and retry.",
        ) from error
    if result.returncode:
        detail = (result.stderr or result.stdout).decode(errors="replace")[-400:]
        raise RuntimeError(f"StyleTTS2 runtime setup failed. {detail}")


async def _verify(directory: Path, versions: dict[str, str]) -> Path:
    executable = runtime_python(directory)
    check = (
        "import importlib.metadata as m,json,sys; "
        "assert all(m.version(n)==v for n,v in json.loads(sys.argv[1]).items()); "
        "import torch,transformers,espeakng_loader,safetensors,scipy,soundfile,num2words"
    )
    try:
        await _step(executable, ["-I", "-B", "-c", check, json.dumps(versions)], directory)
    except RuntimeError as error:
        raise RuntimeError(
            f"StyleTTS2 runtime verification failed in {directory}. "
            "Remove that runtime folder and retry.",
        ) from error
    return executable


def _shared_runtime() -> Path | None:
    shared = paths.shared_data_dir()
    return shared / RUNTIME_FOLDER if shared is not None else None


@dataclass
class StyleTTSRuntime:
    directory: Path = field(default_factory=lambda: speech_data_dir() / RUNTIME_FOLDER)
    manifest: Path = MANIFEST
    fetch: Callable[[PinnedFile, Path], None] = download
    # phrase-gym's runtime, used in place when it passes the check; never created or changed.
    shared: Path | None = field(default_factory=lambda: _shared_runtime())

    async def provide(self) -> Path:
        artifacts = json.loads(self.manifest.read_text(encoding="utf-8"))
        versions = {name: item["version"] for name, item in artifacts.items()}
        if self.shared is not None and self.shared.is_dir():
            with suppress(RuntimeError):
                return await _verify(self.shared, versions)
        if self.directory.exists():
            return await _verify(self.directory, versions)
        print("Coach is installing its StyleTTS2 Serbian CPU runtime once.", flush=True)
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=self.directory.parent,
            prefix=".styletts-runtime-",
        ) as temp:
            root = Path(temp)
            wheels, sources = [], []
            for item in artifacts.values():
                pinned = PinnedFile(item["url"], item["sha256"], item["size"])
                path = root / pinned.url.rsplit("/", 1)[1]
                self.fetch(pinned, path)
                if not verified_file(path, pinned) or path.is_symlink():
                    raise RuntimeError(
                        "StyleTTS2 runtime artifact checksum mismatch.",
                    )
                (wheels if path.suffix == ".whl" else sources).append(str(path))
            staging = root / "runtime"
            await _step(
                await private_python.speech_python(),
                ["-I", "-m", "venv", str(staging)],
                root,
            )
            executable = runtime_python(staging)
            await _step(executable, [*PIP, "install", "--no-index", "--no-deps", *wheels], root)
            # docopt publishes only source; its pure Python build uses the pinned local build tools.
            if sources:
                await _step(
                    executable,
                    [*PIP, "install", "--no-index", "--no-deps", "--no-build-isolation", *sources],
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
