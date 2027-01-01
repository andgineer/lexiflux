"""Rebuild a judged Calibre subset from source texts in an isolated directory."""

import argparse
import hashlib
import json
import tempfile
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import numpy as np

from scripts.benchmark_library import benchmark_text, calibre, codec, lexicon, runtime, store

# isort: split
# Import after benchmark_library has initialized Django.
from lexiflux.language.book_chat import catalog_index, discovery  # noqa: E402
from lexiflux.language.book_chat.meaning import bulk, index  # noqa: E402

TEXT_HASH = "e7e6000658b48161f8804cdd152a32cf997264735e0386d7d86c4b486ca644fa"
POOL_HASH = "d105a1f6d4fc3d5f637fa24b25e2fc7a2f344fa4efa017dd55a9654b2db49cfb"
POOL = (
    3,
    4,
    5,
    6,
    14,
    15,
    17,
    24,
    25,
    26,
    27,
    28,
    40,
    47,
    50,
    51,
    53,
    56,
    57,
    59,
    60,
    61,
    62,
    63,
    64,
    65,
    66,
    67,
    72,
    73,
    75,
    78,
    90,
    93,
    94,
    96,
    104,
    206,
    213,
    249,
    251,
    253,
    272,
    778,
    792,
    811,
    872,
    1080,
    1257,
    1585,
)


def documents(db, entries, embed):
    batch = {}
    for key, entry in entries.items():
        start = perf_counter()
        with tempfile.TemporaryDirectory() as work:
            text = store.read_text(entry.record, Path(work))
        yield key, text, perf_counter() - start
        with patch.object(store, "read_text", return_value=text):
            chunks = store.passages(entry.record)
        selected = np.linspace(0, len(chunks) - 1, min(len(chunks), 32), dtype=int)
        metadata = embed([runtime.PASSAGE_PREFIX + entry.metadata()])
        parts = []
        with db:
            db.execute(
                "INSERT INTO books VALUES(?,?,?,?,NULL,NULL)",
                (key, entry.signature, entry.description, metadata.astype("<f2").tobytes()),
            )
            for offset in range(0, len(selected), index.BATCH_CHUNKS):
                matrix = embed(
                    [
                        runtime.PASSAGE_PREFIX + chunks[i]
                        for i in selected[offset : offset + index.BATCH_CHUNKS]
                    ],
                )
                parts.append(matrix)
                db.execute(
                    "INSERT INTO batches VALUES(?,?,?)",
                    (key, offset, codec.encode(matrix, 16)),
                )
            matrix = np.concatenate(parts)
            sections = np.array_split(matrix, min(len(matrix), catalog_index.SECTIONS))
            summary = np.stack([part.mean(axis=0) for part in [matrix, *sections]])
            summary /= np.maximum(np.linalg.norm(summary, axis=1, keepdims=True), 1e-12)
            db.execute(
                "UPDATE books SET summary=? WHERE id=?",
                (summary.astype("<f2").tobytes(), key),
            )
            batch[key] = (lexicon.VERSION + entry.signature, chunks.document)
            if len(batch) >= lexicon.SEGMENT_SIZE:
                lexicon.append(db, batch)
                batch.clear()
        print(key, len(chunks), flush=True)
    with db:
        if batch:
            lexicon.append(db, batch)
        lexicon.compact(db)


def build(root, folder, entries):
    root.mkdir(mode=0o700)
    with (
        patch.object(calibre, "FOLDER_FILE", root / "16" / "folder"),
        store.connect(folder) as db,
        bulk.batches(lambda: None) as embed,
    ):
        db.execute(f"PRAGMA user_version={100 * codec.ENCODING + codec.BASELINE}")
        benchmark_text(documents(db, entries, embed), root, "sample")
        db.execute("VACUUM")


def variants(root, folder, entries):
    with (
        patch.object(calibre, "FOLDER_FILE", root / "16" / "folder"),
        store.connect(folder) as source,
    ):
        if store.passage_bits(source) != codec.BASELINE or dict(
            source.execute("SELECT id,signature FROM books WHERE summary IS NOT NULL"),
        ) != {k: e.signature for k, e in entries.items()}:
            raise ValueError("Incomplete or stale float16 sample")
        texts = [
            tuple(row)
            for row in source.execute(
                "SELECT id,digest,description FROM documents JOIN books USING(id) ORDER BY id",
            )
        ]
        if hashlib.sha256(json.dumps(texts).encode()).hexdigest() != TEXT_HASH:
            raise ValueError("Extracted texts or descriptions changed. Recheck the judgments.")
        for bits in codec.WIDTHS[1:]:
            with (
                patch.object(calibre, "FOLDER_FILE", root / str(bits) / "folder"),
                store.connect(folder) as db,
            ):
                source.backup(db)
                with db:
                    db.execute(f"PRAGMA user_version={100 * codec.ENCODING + bits}")
                    db.executemany(
                        "UPDATE batches SET vectors=? WHERE book=? AND start=?",
                        (
                            (codec.encode(codec.decode(blob, codec.BASELINE), bits), key, offset)
                            for key, offset, blob in source.execute("SELECT * FROM batches")
                        ),
                    )
                db.execute("VACUUM")


def metrics(hits, relevant, baseline):
    ideal = sum(1 / np.log2(rank + 2) for rank in range(min(10, len(relevant))))
    dcg = sum(1 / np.log2(rank + 2) for rank, key in enumerate(hits) if key in relevant)
    found = len(set(hits).intersection(relevant))
    count = max(len(hits), len(baseline))
    overlap = len(set(hits).intersection(baseline)) / count if count else 1.0
    return [
        found / len(relevant),
        found / 10,
        dcg / ideal,
        float(bool(hits and hits[0] in relevant)),
        overlap,
    ]


def rank(root, request, vector, bits):
    with (
        patch.object(calibre, "FOLDER_FILE", root / str(bits) / "folder"),
        patch.object(index, "embedder_factory") as factory,
    ):
        factory.return_value.embed.return_value = vector
        start = perf_counter()
        hits, coverage = discovery.discover(None, request)
        elapsed = (perf_counter() - start) * 1000
        if any("unavailable" in line or "Incomplete" in line for line in coverage):
            raise RuntimeError(coverage)
        return [item.record.id for item in hits], elapsed


def evaluate(root, folder, entries, cases, widths=codec.WIDTHS):
    results = []
    with bulk.batches(lambda: None) as embed:
        for i, (kind, query, terms, expected) in enumerate(cases):
            if not expected or not set(expected) <= entries.keys():
                raise ValueError("Judgment outside the selected pool")
            request = discovery.Search(query=query, terms=terms)
            start = perf_counter()
            vector = embed([runtime.QUERY_PREFIX + query])
            embedding = (perf_counter() - start) * 1000
            shift = i % len(widths)
            rows = {
                bits: rank(root, request, vector, bits) for bits in widths[shift:] + widths[:shift]
            }
            results.append((kind, expected, rows, embedding))
    print("bits, group, queries, [R@10 P@10 nDCG@10 hit@1 overlap], mean ms, p95 ms")
    print("mean query embedding ms", np.mean([r[3] for r in results]))
    for bits in widths:
        with (
            patch.object(calibre, "FOLDER_FILE", root / str(bits) / "folder"),
            store.connect(folder) as db,
        ):
            print(
                bits,
                store.active_path(folder).stat().st_size,
                db.execute("SELECT sum(length(vectors)) FROM batches").fetchone()[0],
            )
        for group in ["all", *sorted({r[0] for r in results})]:
            scores = []
            times = []
            for kind, expected, rows, _ in results:
                if group in ("all", kind):
                    hits, ms = rows[bits]
                    scores.append(metrics(hits, expected, rows[widths[0]][0]))
                    times.append(ms)
            print(
                bits,
                group,
                len(scores),
                np.mean(scores, axis=0).round(5),
                np.mean(times),
                np.percentile(times, 95),
            )
        print(
            "misses",
            [
                i
                for i, (_, expected, rows, _) in enumerate(results)
                if not set(expected).intersection(rows[bits][0])
            ],
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workdir", type=Path, help="New private directory for disposable indexes")
    args = parser.parse_args()
    folder = calibre.library_dir()
    snapshot = store.snapshot(folder)
    entries = {key: snapshot[key] for key in POOL}
    identities = [
        (key, e.record.title, e.record.author, e.record.languages)
        for key, e in sorted(entries.items())
    ]
    if hashlib.sha256(json.dumps(identities).encode()).hexdigest() != POOL_HASH:
        raise ValueError("The connected catalog does not match the judged editions")
    cases = json.loads(Path(__file__).with_name("library_judgments.json").read_text())
    build(args.workdir, folder, entries)
    variants(args.workdir, folder, entries)
    with (
        patch.object(store, "snapshot", return_value=entries),
        patch.object(calibre, "library_dir", return_value=folder),
        patch.object(calibre, "available", return_value=True),
        patch.object(catalog_index.WORKER, "start"),
        patch.object(discovery, "_imported", return_value=[]),
    ):
        evaluate(args.workdir, folder, entries, cases)


if __name__ == "__main__":
    main()
