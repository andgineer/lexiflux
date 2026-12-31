"""Keep the low-priority E5 process warm while indexing a library."""

import asyncio
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from lexiflux.language.book_chat.meaning import index, runtime
from lexiflux.speech import paths

Batch = Callable[[list[str]], np.ndarray]


async def _start(python: Path, model: Path) -> asyncio.subprocess.Process:
    temp = paths.speech_temp_dir()
    return await asyncio.create_subprocess_exec(
        str(python),
        "-I",
        str(runtime.SCRIPT),
        str(model),
        "-",
        cwd=temp,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={
            "PATH": str(python.parent),
            "LANG": "C.UTF-8",
            "ORT_DISABLE_TELEMETRY": "1",
            "OMP_NUM_THREADS": "2",
            "TMPDIR": str(temp),
        },
    )


async def _batch(process: asyncio.subprocess.Process, texts: list[str]) -> np.ndarray:
    if process.stdin is None or process.stdout is None:
        raise runtime.MeaningRuntimeError("No connection to the embedding worker")
    process.stdin.write(json.dumps(texts).encode() + b"\n")
    await process.stdin.drain()
    data = await process.stdout.readexactly(len(texts) * runtime.DIMENSIONS * 4)
    vectors = np.frombuffer(data, dtype=np.float32).reshape(-1, runtime.DIMENSIONS)
    if not np.isfinite(vectors).all():
        raise runtime.MeaningRuntimeError("Invalid embedding")
    return vectors


@contextmanager
def batches(downloading: Callable[[], None]) -> Iterator[Batch]:
    embedder = index.embedder_factory()
    embedder.prepare(downloading)
    if not isinstance(embedder, runtime.RuntimeEmbedder):
        yield lambda texts: embedder.embed(texts, index.BATCH_SECONDS)
        return
    model = embedder.model.present()
    if model is None:
        raise runtime.MeaningRuntimeError("Missing embedding model")
    with asyncio.Runner() as runner:
        process = runner.run(_start(paths.runtime_python(embedder.runtime), model))
        try:
            yield lambda texts: runner.run(
                asyncio.wait_for(_batch(process, texts), index.BATCH_SECONDS),
            )
        finally:
            if process.returncode is None:
                process.kill()
            runner.run(process.wait())
