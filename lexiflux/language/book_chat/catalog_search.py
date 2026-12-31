"""Rank books locally, then check the strongest candidates against their passage vectors."""

import sqlite3
from dataclasses import dataclass

import numpy as np

from lexiflux.language.book_chat import calibre, vector_codec
from lexiflux.language.book_chat import catalog_store as store

SHORTLIST = 40
RESULTS = 10
TOP_PASSAGES = 8
NOTE_CHARS = 220


@dataclass
class Match:
    key: int
    score: float
    description: str
    full_text: bool


def score(row: sqlite3.Row, query: np.ndarray) -> Match:
    metadata = float(store.vectors(row["metadata"])[0] @ query)
    score = metadata
    if row["summary"]:
        similarities = store.vectors(row["summary"]) @ query
        # Reward recurring themes across the book, not just an isolated matching sentence.
        whole = float(similarities[0])
        section = float(np.sort(similarities[1:])[-3:].mean())
        score = 0.45 * whole + 0.30 * section + 0.25 * metadata
    return Match(row["id"], score, row["description"][:NOTE_CHARS], bool(row["summary"]))


def rerank(db: sqlite3.Connection, match: Match, query: np.ndarray) -> None:
    bits = store.passage_bits(db)
    scores = [
        vector_codec.decode(row[0], bits) @ query
        for row in db.execute("SELECT vectors FROM batches WHERE book=?", (match.key,))
    ]
    if scores:
        best = np.sort(np.concatenate(scores))[-TOP_PASSAGES:]
        match.score = 0.75 * match.score + 0.25 * float(best.mean())


def ranked(query: np.ndarray) -> tuple[list[Match], str]:
    if not calibre.available() or not (folder := calibre.library_dir()):
        return [], "No Calibre library connected."
    entries = store.snapshot(folder)
    matches = []
    with store.connect(folder) as db:
        db.execute("BEGIN")
        for row in db.execute("SELECT * FROM books WHERE metadata IS NOT NULL"):
            entry = entries.get(row["id"])
            if (
                entry
                and entry.signature == row["signature"]
                and entry.description == row["description"]
            ):
                matches.append(score(row, query))
        matches.sort(key=lambda match: -match.score)
        shortlist = matches[:SHORTLIST]
        for match in shortlist:
            if match.full_text:
                rerank(db, match, query)
    shortlist.sort(key=lambda match: -match.score)
    full = sum(match.full_text for match in matches)
    coverage = (
        f"Calibre: searched {len(matches)} of {len(entries)} records, {full} with full text."
        " The others use catalog metadata only. These are possible matches, not proof of the plot."
    )
    return shortlist, coverage
