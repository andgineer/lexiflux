"""Passage-only codecs. Metadata and centroids always retain float16 precision."""

import sqlite3
from collections.abc import Callable

import numpy as np

from lexiflux.language.book_chat.meaning.runtime import DIMENSIONS

BASELINE = 16
ENCODING = 1
INT8 = 8
DEFAULT_BITS = INT8
DEFAULT_VERSION = ENCODING * 100 + DEFAULT_BITS
# 16 INT8 passages occupy 6,176 bytes. Avoid the unused space of two 4 KiB pages.
PAGE_SIZE = 2048
WIDTHS = (BASELINE, INT8, 6, 4)


def encode(matrix: np.ndarray, bits: int) -> bytes:
    if bits == BASELINE:
        return matrix.astype("<f2").tobytes()
    if bits not in WIDTHS:
        raise ValueError("Unsupported passage encoding")
    limit = (1 << (bits - 1)) - 1
    scale = np.maximum(np.abs(matrix).max(axis=1, keepdims=True) / limit, 1e-7)
    values = np.rint(matrix / scale).astype(np.int8)
    if bits == INT8:
        data = values.tobytes()
    else:
        unsigned = (values + limit).astype(np.uint8)
        data = np.packbits(np.unpackbits(unsigned[..., None], axis=-1)[..., -bits:]).tobytes()
    return scale.astype("<f2").tobytes() + data


def decode(data: bytes, bits: int) -> np.ndarray:
    if bits == BASELINE:
        return np.frombuffer(data, dtype="<f2").reshape(-1, DIMENSIONS).astype(np.float32)
    size = DIMENSIONS * bits // 8 + 2
    if bits not in WIDTHS or len(data) % size:
        raise ValueError("Invalid passage batch")
    count = len(data) // size
    scale = np.frombuffer(data, dtype="<f2", count=count).astype(np.float32)
    if bits == INT8:
        values = np.frombuffer(data, dtype=np.int8, offset=count * 2)
    else:
        packed = np.frombuffer(data, dtype=np.uint8, offset=count * 2)
        digits = np.unpackbits(packed).reshape(-1, bits)
        values = (digits @ (1 << np.arange(bits - 1, -1, -1))).astype(np.int8)
        values -= (1 << (bits - 1)) - 1
    return values.reshape(count, DIMENSIONS) * scale[:, None]


def convert(
    source: sqlite3.Connection,
    dest: sqlite3.Connection,
    bits: int,
    checkpoint: Callable[[], None] = lambda: None,
) -> None:
    """Convert a frozen generation, resuming after the last committed book."""
    dest.execute(
        "CREATE TABLE IF NOT EXISTS batches(book INTEGER,start INTEGER,"
        "vectors BLOB, PRIMARY KEY(book,start))",
    )
    version = ENCODING * 100 + bits
    if dest.execute("PRAGMA user_version").fetchone()[0] not in (0, version):
        raise ValueError("Different codec in staging index")
    dest.execute(f"PRAGMA user_version={version}")
    last = dest.execute("SELECT coalesce(max(book),0) FROM batches").fetchone()[0]
    for (key,) in source.execute(
        "SELECT DISTINCT book FROM batches WHERE book>? ORDER BY book",
        (last,),
    ):
        checkpoint()
        with dest:
            for start, blob in source.execute(
                "SELECT start,vectors FROM batches WHERE book=? ORDER BY start",
                (key,),
            ):
                matrix = decode(blob, BASELINE)
                encoded = encode(matrix, bits)
                if not np.isfinite(decode(encoded, bits)).all():
                    raise ValueError("Nonfinite passage vectors")
                dest.execute("INSERT INTO batches VALUES (?,?,?)", (key, start, encoded))
    if (
        source.execute("SELECT count(*) FROM batches").fetchone()[0]
        != dest.execute("SELECT count(*) FROM batches").fetchone()[0]
    ):
        raise ValueError("Incomplete passage migration")
