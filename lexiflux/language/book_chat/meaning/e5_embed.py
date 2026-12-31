"""Runs inside the meaning-search runtime, never in lexiflux's own Python.

Usage: python -I e5_embed.py <model folder> <texts.json>; writes float32 vectors to stdout.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any

MAX_TOKENS = 512
THREADS = 2
# XLM-RoBERTa's ids: sentencepiece ids shifted by one, with these four first.
BOS, PAD, EOS, UNK = 0, 1, 2, 3
SENTENCEPIECE_OFFSET = 1
IDLE_PRIORITY_CLASS = 0x40


def lowest_priority() -> None:
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), IDLE_PRIORITY_CLASS)
    else:
        os.nice(19)


def token_ids(processor: Any, text: str) -> list[int]:
    pieces = [piece + SENTENCEPIECE_OFFSET if piece else UNK for piece in processor.encode(text)]
    return [BOS, *pieces[: MAX_TOKENS - 2], EOS]


def session_options(onnxruntime: Any) -> Any:
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = THREADS
    options.inter_op_num_threads = 1
    options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
    options.log_severity_level = 3
    return options


def embed(session: Any, processor: Any, texts: list[str]) -> Any:
    import numpy as np  # noqa: PLC0415

    rows = [token_ids(processor, text) for text in texts]
    width = max(len(row) for row in rows)
    input_ids = np.full((len(rows), width), PAD, dtype=np.int64)
    mask = np.zeros((len(rows), width), dtype=np.int64)
    for index, row in enumerate(rows):
        input_ids[index, : len(row)] = row
        mask[index, : len(row)] = 1
    feeds = {"input_ids": input_ids, "attention_mask": mask}
    names = {item.name for item in session.get_inputs()}
    if "token_type_ids" in names:
        feeds["token_type_ids"] = np.zeros_like(input_ids)
    hidden = session.run(None, feeds)[0]
    weights = mask[..., None].astype(np.float32)
    mean = (hidden * weights).sum(axis=1) / weights.sum(axis=1)
    norms = np.linalg.norm(mean, axis=1, keepdims=True)
    return (mean / np.maximum(norms, 1e-12)).astype(np.float32)


def main(arguments: list[str]) -> None:
    lowest_priority()
    import onnxruntime  # noqa: PLC0415  # pyrefly: ignore[missing-import]
    import sentencepiece  # noqa: PLC0415  # pyrefly: ignore[missing-import]

    model = Path(arguments[0])
    session = onnxruntime.InferenceSession(
        str(model / "onnx" / "model_quantized.onnx"),
        sess_options=session_options(onnxruntime),
        providers=["CPUExecutionProvider"],
    )
    processor = sentencepiece.SentencePieceProcessor(
        model_file=str(model / "sentencepiece.bpe.model"),
    )
    if arguments[1] == "-":
        for line in sys.stdin.buffer:
            sys.stdout.buffer.write(embed(session, processor, json.loads(line)).tobytes())
            sys.stdout.buffer.flush()
        return
    texts = json.loads(Path(arguments[1]).read_text(encoding="utf-8"))
    sys.stdout.buffer.write(embed(session, processor, texts).tobytes())


if __name__ == "__main__":
    main(sys.argv[1:])
