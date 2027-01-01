"""Check the benchmark's file accounting and replay independently of external tools."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from lexiflux.language.book_chat import lexicon
from scripts.benchmark_catalog_space import replay, sample


@pytest.mark.skipif(not Path("/dev/fd").is_dir(), reason="Unix descriptor sampling")
def test_sample_counts_unlinked_sqlite_files_without_duplicating_links(tmp_path):
    root = tmp_path / "measured"
    root.mkdir()
    before, _ = sample(root)
    journal = root / "catalog.sqlite3-journal"
    journal.write_bytes(b"journal")
    os.link(journal, root / "same")
    scratch = root / "scratch"
    scratch.mkdir()
    (scratch / "source-link").symlink_to(journal)
    vacuum = scratch / "temporary"
    with vacuum.open("wb") as stream:
        stream.write(b"vacuum")
        stream.flush()
        vacuum.unlink()
        sizes, _ = sample(root)
    assert sizes["unlinked"] - before["unlinked"] == len(b"vacuum")
    assert sizes.total() - before.total() == len(b"journalvacuum")


def test_replay_preserves_sparse_ids_and_exact_counts_across_segments():
    with (
        closing(sqlite3.connect(":memory:")) as source,
        closing(sqlite3.connect(":memory:")) as target,
    ):
        for db in (source, target):
            db.executescript(lexicon.SCHEMA)
        lexicon.append(
            source,
            {
                key * 100: ("sig", lexicon.Document.parse(f"Word word word {key}"))
                for key in range(1, lexicon.SEGMENT_SIZE + 2)
            },
        )
        replay(source, target)
        assert target.execute("SELECT max(segment) FROM documents").fetchone() == (2,)
        lexicon.compact(target)
        for table in ("documents", "vocabulary"):
            sql = f"SELECT * FROM {table} ORDER BY 1,2"
            assert target.execute(sql).fetchall() == source.execute(sql).fetchall()
