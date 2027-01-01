"""Run with python -m scripts.benchmark_library. Outputs aggregate metrics only."""

# Django models need the initialized app registry before importing search code.
# ruff: noqa: E402

import argparse
import json
import os
import resource
import sqlite3
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from time import perf_counter as now

import django
import numpy as np

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.django_settings")
django.setup()

from lexiflux.language.book_chat import calibre, lexicon
from lexiflux.language.book_chat import catalog_store as store
from lexiflux.language.book_chat import vector_codec as codec
from lexiflux.language.book_chat.meaning import runtime

# The reference collection's known positives, chosen by plot before scoring.
JUDGMENTS = {
    "young archer changes allegiance in a medieval English civil war": {1585},
    "boy goes to wizard school and discovers a secret": {90, 93, 94},
    "человек выживает в одиночестве на необитаемом острове": {213, 842},
    "space expedition encounters mysterious monolith": {249, 251, 253, 272},
    "detective investigates mysteries with Doctor Watson": {778},
    "Джекил и Хайд": {439},
    "Frodo Baggins": {1257, 1536},
    "Azkaban": {93},
}
TERMS = ("Watson", "Holmes", "Frodo", "Harry", "Azkaban", "rat", "замок", "knight")


def size(db):
    return (
        db.execute("pragma page_count").fetchone()[0] * db.execute("pragma page_size").fetchone()[0]
    )


def sample(db, limit, queries):
    strata = defaultdict(list)
    wanted = set.union(*queries.values())
    for key, sig, length in db.execute(
        "SELECT id,signature,(SELECT sum(length(vectors)) FROM batches WHERE book=id)"
        " FROM books ORDER BY id",
    ):
        _, title, _, lang, path = json.loads(sig)
        script = "cyrillic" if any("А" <= c <= "я" for c in title) else "other"
        fmt = Path(path[0]).suffix if path else ""
        strata[tuple(lang), script, fmt, (length or 0) // 500000 if length else -1].append(key)
    while len(wanted) < limit and any(strata.values()):
        for keys in strata.values():
            if keys:
                wanted.add(keys.pop(0))
                if len(wanted) == limit:
                    break
    return wanted


def measure_queries(db, fts, stats):
    for name, conn, sql in [
        ("fts", fts, "SELECT rowid FROM idx WHERE idx MATCH ?"),
        ("postings", db, "SELECT postings FROM vocabulary WHERE lookup=?"),
    ]:
        stats[name + "_bytes"] = size(conn)
        start = now()
        for word in TERMS:
            rows = list(conn.execute(sql, (lexicon.normalize(word),)))
            if conn is db:
                for (blob,) in rows:
                    list(lexicon.unpacked(blob))
        stats[name + "_query_ms"] = (now() - start) * 1000 / len(TERMS)


def measure_replacement(db, fts, stats, replacement):
    key, doc, body = replacement
    start = now()
    lexicon.append(db, {key: ("v", doc)})
    stats["replace_s"] = now() - start
    start = now()
    with fts:
        fts.execute("INSERT OR REPLACE INTO idx(rowid,body) VALUES (?,?)", (key, body))
    stats["fts_replace_s"] = now() - start


def measure_deletion(db, fts, stats, key):
    # Discard each timed deletion to keep the same corpus for compaction.
    for prefix, conn, sql in [
        ("postings", db, "DELETE FROM documents WHERE id=?"),
        ("fts", fts, "DELETE FROM idx WHERE rowid=?"),
    ]:
        conn.execute("SAVEPOINT timing")
        start = now()
        conn.execute(sql, (key,))
        stats[prefix + "_delete_ms"] = (now() - start) * 1000
        conn.execute("ROLLBACK TO timing")
        conn.execute("RELEASE timing")


def benchmark_text(documents, root, label):
    with (
        closing(sqlite3.connect(root / f"{label}-postings")) as db,
        closing(sqlite3.connect(root / f"{label}-fts")) as fts,
    ):
        db.executescript(lexicon.SCHEMA)
        fts.execute("CREATE VIRTUAL TABLE idx USING fts5(body,detail=none,columnsize=1)")
        batch = {}
        stats = defaultdict(float)
        growth = []
        replacement = None
        for key, text, elapsed in documents:
            stats["extraction_s"] += elapsed
            if not text.strip():
                stats["no_text"] += 1
                continue
            stats["documents"] += 1
            start = now()
            doc = lexicon.Document.parse(text)
            stats["tokenize_s"] += now() - start
            body = " ".join(lexicon.normalize(word) for word in doc.counts.elements())
            start = now()
            with fts:
                fts.execute("INSERT INTO idx(rowid,body) VALUES (?,?)", (key, body))
            stats["fts_s"] += now() - start
            batch[key] = ("v", doc)
            replacement = key, doc, body
            if len(batch) >= lexicon.SEGMENT_SIZE:
                start = now()
                lexicon.append(db, batch)
                stats["postings_s"] += now() - start
                batch = {}
                growth.append(
                    db.execute("SELECT count(distinct form) FROM vocabulary").fetchone()[0],
                )
        if replacement is None:
            return
        start = now()
        lexicon.append(db, batch)
        stats["postings_s"] += now() - start
        stats["segments_bytes"] = size(db)
        measure_replacement(db, fts, stats, replacement)
        measure_deletion(db, fts, stats, replacement[0])
        start = now()
        lexicon.compact(db)
        stats["compact_s"] = now() - start
        stats["peak_database_bytes"] = size(db)
        db.execute("VACUUM")
        with fts:
            fts.execute("INSERT INTO idx(idx) VALUES('optimize')")
        fts.execute("VACUUM")
        measure_queries(db, fts, stats)
        stats["postings_docs_s"] = stats["documents"] / (stats["postings_s"] + stats["tokenize_s"])
        stats["fts_docs_s"] = stats["documents"] / (stats["fts_s"] + stats["tokenize_s"])
        print(
            label,
            dict(stats),
            growth,
            db.execute("SELECT count(*) FROM vocabulary").fetchone()[0],
            flush=True,
        )


def extract(entries, selected):
    for key, entry in entries.items():
        if key in selected:
            start = now()
            with tempfile.TemporaryDirectory() as work:
                try:
                    text = store.read_text(entry.record, Path(work))
                except Exception:  # noqa: BLE001
                    text = ""
            yield key, text, now() - start


def vectors(db, root, queries):
    if store.passage_bits(db) != codec.BASELINE:
        print("Skipping codec comparison. Supply an original float16 cache with --baseline.")
        return
    embedder = runtime.RuntimeEmbedder()
    if not embedder.installed():
        raise RuntimeError("Install meaning search first")
    query = embedder.embed([runtime.QUERY_PREFIX + q for q in queries], 90)
    baseline = []
    for bits in codec.WIDTHS:
        with closing(sqlite3.connect(root / str(bits))) as out:
            out.execute(f"PRAGMA page_size={codec.PAGE_SIZE}")
            out.execute("pragma synchronous=OFF")
            start = now()
            codec.convert(db, out, bits)
            out.executescript(store.SCHEMA)
            out.executemany(
                "INSERT INTO books VALUES (?,?,?,?,?,?)",
                db.execute("SELECT * FROM books"),
            )
            out.commit()
            elapsed = now() - start
            scores = {}
            start = now()
            for (key,) in out.execute("SELECT id FROM books WHERE summary IS NOT NULL"):
                matrix = np.concatenate(
                    [
                        codec.decode(blob, bits)
                        for (blob,) in out.execute(
                            "SELECT vectors FROM batches WHERE book=?",
                            (key,),
                        )
                    ],
                )
                scores[key] = np.sort(matrix @ query.T, axis=0)[-8:].mean(axis=0)
            seconds = now() - start
            top = [set(sorted(scores, key=lambda k: -scores[k][j])[:10]) for j in range(len(query))]
            baseline = baseline or top
            hits = [
                len(ids & relevant) for ids, relevant in zip(top, queries.values(), strict=True)
            ]
            print(
                bits,
                {
                    "bytes": size(out),
                    "migration_s": elapsed,
                    "batched_query_ms": seconds * 1000 / len(query),
                    "overlap": np.mean(
                        [len(a & b) / 10 for a, b in zip(baseline, top, strict=True)],
                    ),
                    "known_precision10": np.mean(hits) / 10,
                    "known_recall10": np.mean(
                        [n / len(r) for n, r in zip(hits, queries.values(), strict=True)],
                    ),
                },
                flush=True,
            )
        (root / str(bits)).unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=int, default=64, help="Zero skips lexical extraction")
    parser.add_argument("--baseline", type=Path, help="Original float16 catalog for this library")
    parser.add_argument(
        "--judgments",
        type=Path,
        help="JSON mapping queries to relevant numeric IDs",
    )
    parser.add_argument(
        "--imports",
        type=Path,
        help="Optional read-only SQLite database of imported books",
    )
    args = parser.parse_args()
    folder = calibre.library_dir()
    if not folder:
        raise SystemExit("Connect a library first")
    path = args.baseline.resolve() if args.baseline else store.active_path(folder)
    with (
        tempfile.TemporaryDirectory() as temp,
        closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db,
    ):
        root = Path(temp)
        db.execute("BEGIN")
        print("baseline", size(db), flush=True)
        entries = store.snapshot(folder)
        fresh = {
            key
            for key, sig in db.execute("SELECT id,signature FROM books")
            if key in entries and entries[key].signature == sig
        }
        print("fresh for extraction", len(fresh), flush=True)
        # Isolate OCR, including all newly generated files.
        calibre.FOLDER_FILE = root / "library"
        queries = (
            JUDGMENTS
            if not args.judgments
            else {q: set(v) for q, v in json.loads(args.judgments.read_text()).items()}
        )
        vectors(db, root, queries)
        if args.imports:
            with closing(
                sqlite3.connect(args.imports.resolve().as_uri() + "?mode=ro", uri=True),
            ) as imports:
                if imports.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='lexiflux_bookdiscovery'",
                ).fetchone():
                    print(
                        "production import count, compressed form bytes",
                        imports.execute(
                            "SELECT count(*),sum(length(forms)) FROM lexiflux_bookdiscovery",
                        ).fetchone(),
                    )
                books = imports.execute("SELECT id FROM lexiflux_book")
                benchmark_text(
                    (
                        (
                            k,
                            " ".join(
                                store.plain(s)
                                for (s,) in imports.execute(
                                    "SELECT content FROM lexiflux_bookpage"
                                    " WHERE book_id=? ORDER BY number",
                                    (k,),
                                )
                            ),
                            0,
                        )
                        for (k,) in books
                    ),
                    root,
                    "imports",
                )
                print(
                    "import passage bytes",
                    imports.execute(
                        "SELECT sum(length(vectors)) FROM lexiflux_bookmeaningindex",
                    ).fetchone()[0],
                )
        if args.sample:
            selected = sample(db, args.sample, queries) & fresh
            benchmark_text(extract(entries, selected), root, "calibre")
        print(
            "peak RSS bytes",
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            * (1 if sys.platform == "darwin" else 1024),
        )


if __name__ == "__main__":
    main()
