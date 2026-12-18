import asyncio
import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Protocol

import numpy as np

from lexiflux.speech import paths, piper_runtime, worker
from lexiflux.speech.bounded_process import OutputLimitError, run_bounded
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.piper_wheels import WHEEL_HASHES
from lexiflux.speech.qwen_model import PinnedModel
from lexiflux.speech.voice_download import PinnedFile, download

MODEL = "Xenova/multilingual-e5-small"
REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
MANIFEST = Path(__file__).with_name("e5_model_files.json")
SCRIPT = Path(__file__).with_name("e5_embed.py")
DIMENSIONS = 384
PASSAGE_PREFIX = "passage: "
QUERY_PREFIX = "query: "
SENTENCEPIECE = "sentencepiece==0.2.3"
# The Piper runtime's own pins of these packages, plus sentencepiece for the tokenizer.
SHARED_PINS = (
    "onnxruntime==1.31.0",
    "numpy==2.5.4",
    "flatbuffers==25.12.19",
    "packaging==25.0",
    "protobuf==7.36.2",
)
WHEELS: dict[str, tuple[str, ...]] = {
    **{name: WHEEL_HASHES[name] for name in SHARED_PINS},
    SENTENCEPIECE: (
        "80fe42d6ecd3860ee43327de31687f222af8e93f7d66e248d241cf9a0466eb73",  # macOS 11+ arm64
        "dfc31f9f133a2712d396efa94d666c2ad83d5611ce34f11339429c6831253014",  # Linux aarch64
        "4d82f2a0f704f5d0cf027bc8cc5ad49e23c11a9cc0b5bd08ca51985917963bf5",  # Linux x86_64
        "84e9def430ca8cc848b84adb304ffb77bff151cfc7dc66eb881f0385258f536b",  # Windows x86_64
    ),
}
RUNTIME_FOLDER = "meaning-search-onnxruntime-1.31.0-sentencepiece-0.2.3"
LABEL = "meaning-search"
STDERR_LIMIT = 64 * 1024


class MeaningRuntimeError(RuntimeError):
    pass


def supported() -> bool:
    """Where the pinned onnxruntime and sentencepiece wheels exist for the private Python."""
    return worker.supported_platform()


@dataclass
class E5Model(PinnedModel):
    repo: ClassVar[str] = MODEL
    revision: ClassVar[str] = REVISION
    name: ClassVar[str] = "Meaning-search"
    announcement: ClassVar[str] = (
        "lexiflux is downloading its meaning-search model ({megabytes:.0f} MB) once."
    )
    replaces_unverified: ClassVar[bool] = True

    directory: Path = field(default_factory=lambda: paths.speech_cache_dir() / f"e5-{REVISION}")
    manifest: Path = MANIFEST
    fetch: Callable[[PinnedFile, Path], None] = download
    shared: Path | None = None

    def present(self) -> Path | None:
        # Status checks ask every few seconds: files unchanged since they were verified pass.
        signature = _signature(self.directory)
        if signature and _VERIFIED.get(self.directory) == signature:
            return self.directory
        found = super().present()
        if found is not None:
            _VERIFIED[found] = _signature(found)
        return found


_VERIFIED: dict[Path, tuple[tuple[str, int, int, bool], ...]] = {}


def _signature(directory: Path) -> tuple[tuple[str, int, int, bool], ...]:
    if not directory.is_dir():
        return ()
    entries = []
    for path in directory.rglob("*"):
        info = path.lstat()
        entries.append(
            (str(path.relative_to(directory)), info.st_size, info.st_mtime_ns, path.is_symlink()),
        )
    return tuple(sorted(entries))


def runtime_dir() -> Path:
    return paths.speech_data_dir() / RUNTIME_FOLDER


class Embedder(Protocol):
    def installed(self) -> bool: ...

    def prepare(self, downloading: Callable[[], None]) -> None: ...

    def embed(self, texts: list[str], timeout: float) -> np.ndarray: ...


@dataclass
class RuntimeEmbedder:
    """E5 in its own runtime: one bounded child process per call, at the lowest priority."""

    model: E5Model = field(default_factory=E5Model)
    runtime: Path = field(default_factory=runtime_dir)
    install_step: piper_runtime.Runner = piper_runtime.run_step

    def installed(self) -> bool:
        return runtime_python(self.runtime).is_file() and self.model.present() is not None

    def prepare(self, downloading: Callable[[], None]) -> None:
        python = runtime_python(self.runtime)
        if not python.is_file() or self.model.present() is None:
            downloading()
        if not python.is_file():
            # An incomplete runtime (an interrupted install) is installed again from scratch.
            shutil.rmtree(self.runtime, ignore_errors=True)
            asyncio.run(
                piper_runtime.install_pinned_runtime(
                    self.runtime,
                    WHEELS,
                    LABEL,
                    run=self.install_step,
                ),
            )
        self.model.provide()

    def embed(self, texts: list[str], timeout: float) -> np.ndarray:
        python = runtime_python(self.runtime)
        model = self.model.present()
        if not python.is_file() or model is None:
            raise MeaningRuntimeError("the meaning-search model is not installed")
        return asyncio.run(self._run(python, model, texts, timeout))

    async def _run(self, python: Path, model: Path, texts: list[str], timeout: float) -> np.ndarray:
        temp = paths.speech_temp_dir()
        with tempfile.TemporaryDirectory(dir=temp, prefix=".e5-") as folder:
            source = Path(folder) / "texts.json"
            source.write_text(json.dumps(texts, ensure_ascii=False), encoding="utf-8")
            # onnxruntime otherwise keeps a telemetry device id in the home folder.
            environment = {
                "PATH": str(python.parent),
                "LANG": "C.UTF-8",
                "ORT_DISABLE_TELEMETRY": "1",
                "OMP_NUM_THREADS": "2",
                "TMPDIR": str(temp),
            }
            expected = len(texts) * DIMENSIONS * 4
            try:
                result = await run_bounded(
                    python,
                    ["-I", str(SCRIPT), str(model), str(source)],
                    cwd=Path(folder),
                    environment=environment,
                    timeout=timeout,
                    stdout_limit=expected,
                    stderr_limit=STDERR_LIMIT,
                )
            except OutputLimitError as error:
                raise MeaningRuntimeError("the meaning-search runtime wrote too much") from error
        if result.returncode:
            detail = result.stderr.decode(errors="replace").strip()[-300:]
            raise MeaningRuntimeError(f"the meaning-search runtime failed: {detail}")
        if len(result.stdout) != expected:
            raise MeaningRuntimeError("the meaning-search runtime returned no vectors")
        return np.frombuffer(result.stdout, dtype=np.float32).reshape(len(texts), DIMENSIONS)
