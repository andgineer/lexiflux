"""Read-only, permission-filtered discovery shared by Library and reader chat."""

import hashlib
import json
import math
import sqlite3
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import cached_property
from heapq import nlargest
from typing import Annotated, Any, Literal

import numpy as np
import regex
from django.db import DatabaseError
from django.db.models.functions import Length
from pydantic import BaseModel, Field

from lexiflux.language.book_chat import calibre, catalog_index, catalog_search, lexicon
from lexiflux.language.book_chat import catalog_store as store
from lexiflux.language.book_chat.meaning import index, runtime
from lexiflux.models import Book, BookDiscovery, BookMeaningIndex

MAX_QUERY = 300
TOP = 10
MAX_FORMS = 20
MIN_STEM = 3
MAX_INSPECTED = 100_000
# Calibre codes and their Lexiflux equivalents, plus Traditional Chinese.
KNOWN_LANGUAGES = {*calibre.LANGUAGE_CODES, *calibre.LANGUAGE_CODES.values(), "zh-TW"}


class Search(BaseModel):
    query: str = Field(
        default="",
        max_length=MAX_QUERY,
        description="Describe plot or themes for meaning search, or give title/author keywords.",
    )
    translations: list[Annotated[str, Field(max_length=315)]] = Field(
        default_factory=list,
        max_length=5,
        description=(
            "For plots only, translate query for each listed language. "
            'Use "language code: plot description" strings. Keep query as the original.'
        ),
    )
    source: Literal["both", "lexiflux", "calibre"] = "both"
    language: str = Field(default="", max_length=12, description="Optional ISO language code.")
    terms: str = Field(
        default="",
        max_length=240,
        description=(
            "Required words. Separate groups with spaces and alternative spellings, "
            "inflections, translations or aliases with |. All groups must match."
        ),
    )
    vocabulary: str = Field(
        default="",
        max_length=48,
        description="Check attested spellings with * or ? wildcards. Append * for prefix.",
    )
    edits: int = Field(
        default=0,
        ge=0,
        le=2,
        description="Maximum edit distance for vocabulary lookup.",
    )


@dataclass
class Item:
    key: str
    title: str
    author: str
    language: str
    book: Book | None = None
    record: calibre.CalibreBook | None = None
    digest: str = ""
    length: int = 0
    segment: int = 0
    lexical_failed: bool = False
    semantic_failed: bool = False
    vector: bool = False
    full: bool = False
    evidence: str = "Catalog metadata"
    description: str = ""
    counts: Counter[str] = field(default_factory=Counter)
    aliases: list[str] = field(default_factory=list)

    def identity(self) -> tuple[Any, ...] | None:
        if self.record:
            a, b = self.record.library_uuid, self.record.book_uuid
        elif self.book:
            a, b = self.book.calibre_library_uuid, self.book.calibre_book_uuid
        else:
            return None
        return (a, b) if a and b else None

    def edition_keys(self) -> set[tuple[Any, ...]]:
        keys = {("source", key) for key in (self.key, *self.aliases)}
        if identity := self.identity():
            keys.add(("uuid", *identity))
        if self.digest and self.language in KNOWN_LANGUAGES:
            keys.add(("digest", self.digest, self.language))
        return keys

    def include(self, other: "Item") -> None:
        self.book = self.book or other.book
        self.record = self.record or other.record
        self.aliases = sorted({*self.aliases, other.key, *other.aliases} - {self.key})

    def card(self, ref: str) -> dict[str, Any]:
        record = self.record
        return {
            "id": ref,
            "title": self.title[:200],
            "author": self.author[:200],
            "language": self.language,
            "evidence": self.evidence[:300],
            "code": self.book.code if self.book else None,
            "calibre": None
            if record is None
            else {
                "library": record.library.name,
                "id": str(record.id),
                "url": calibre.show_book_url(record.library, record.id),
            },
        }

    def describe(self, ref: str) -> str:
        sources = (["Lexiflux"] if self.book else []) + (["Calibre"] if self.record else [])
        return (
            f"[{ref}] · {self.title[:150]} — {self.author[:100]} "
            f"({self.language}, {', '.join(sources)}). {self.evidence[:240]}"
        )


@dataclass
class ReaderEdition:
    """Never expose the open edition through an unrestricted other-book search."""

    book: Book

    @cached_property
    def digest(self) -> str:
        indexed = (
            BookDiscovery.objects.filter(book=self.book, version=lexicon.VERSION)
            .values_list("digest", flat=True)
            .first()
        )
        if indexed is not None:
            return indexed
        # A reader can ask about other books before the background index is ready.
        plain = " ".join(lexicon.imported_text(self.book).split())
        return hashlib.sha256(plain.encode()).hexdigest() if plain else ""

    def matches(self, item: Item) -> bool:
        if item.book == self.book or (item.digest and item.digest == self.digest):
            return True
        pair = self.book.calibre_library_uuid, self.book.calibre_book_uuid
        if all(pair) and (identity := item.identity()):
            return pair == identity
        # Older imports lack provenance. This conservative fallback applies only
        # to the reader's exclusion, never to merging Library results.
        words = lexicon.metadata_words
        return words(item.title) == words(self.book.title) and words(item.author) == words(
            self.book.author.name,
        )


def _editions(items: list[Item]) -> dict[str, int]:
    """Group verified copies without combining their evidence or changing their rank."""
    parent = list(range(len(items)))

    def root(i: int) -> int:
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # A single copy may connect a text match and a UUID match seen separately.
    # Always join at the earliest index so key iteration order cannot affect ranking.
    known: dict[tuple[Any, ...], int] = {}
    for i, item in enumerate(items):
        for key in item.edition_keys():
            a, b = root(i), root(known.setdefault(key, i))
            parent[max(a, b)] = min(a, b)
    return {item.key: root(i) for i, item in enumerate(items)}


def merge(hits: list[Item], candidates: Iterable[Item] = ()) -> list[Item]:
    """Keep the first hit per edition. Unranked copies can link hits or supply destinations."""
    if not hits:
        return []
    preferred = {hit.key for hit in hits}
    items = hits + [item for item in candidates if item.key not in preferred]
    editions = _editions(items)
    result = []
    for i, item in enumerate(items):
        first = editions[item.key]
        if first >= len(hits):
            continue
        if first == i:
            result.append(item)
        else:
            hits[first].include(item)
    return result


def inflections(word: str, language: str) -> set[str]:
    """Small productive paradigms. Only attestations from matching documents count."""
    forms = {word}
    if len(word) < MIN_STEM or not word.isalpha():
        return forms
    if language == "en" and word.isascii():
        if word.endswith("y") and word[-2] not in "aeiou":
            forms.add(word[:-1] + "ies")
        elif word.endswith(("s", "x", "ch", "sh", "z")):
            forms.add(word + "es")
        else:
            forms.add(word + "s")
    if language == "ru" and regex.fullmatch(r"\p{Cyrillic}+", word):
        if word[-1] in "бвгджзклмнпрстфхцчшщ":
            forms.update(word + ending for ending in ("а", "у", "ом", "е"))
        elif word.endswith("а"):
            forms.update(word[:-1] + ending for ending in ("ы", "и", "е", "у", "ой"))
    return forms


# A group matches if all tokens of at least one alternative occur in the book.
Group = list[set[str]]


def _groups(request: Search) -> list[Group]:
    groups: list[Group] = []
    for word in request.terms.split():
        alternatives: Group = []
        for spelling in word.split("|"):
            if not spelling:
                continue
            parts = {lexicon.normalize(t) for t in lexicon.tokens(spelling)}
            if len(parts) > 1:
                alternatives.append(parts)
            else:
                token = next(iter(parts), lexicon.normalize(spelling))
                alternatives.extend({form} for form in inflections(token, request.language.lower()))
        if alternatives:
            groups.append(alternatives)
    return groups


def _coverage(name: str, items: list[Item]) -> str:
    if not items:
        return f"{name}: 0 records. This search scope is empty."
    lexical = sum(i.length > 0 for i in items)
    full = sum(i.full for i in items)
    status = (
        f"{name}: {len(items)} records, {lexical} lexical, "
        f"{sum(i.lexical_failed for i in items)} lexical failures, "
        f"{full} with full text vectors, "
        f"{sum(i.semantic_failed for i in items)} semantic failures."
    )
    if lexical < len(items):
        status += f" Incomplete word search: {len(items) - lexical} without indexed text."
    if full < len(items):
        status += f" Incomplete meaning search: {len(items) - full} without full text vectors."
    return status


def _imported(
    user: Any,
    request: Search,
    reader: ReaderEdition | None,
    queue: bool,
) -> list[Item]:
    books = Book.visible_to(user).order_by("pk")
    if reader:
        books = books.exclude(pk=reader.book.pk)
    if request.language:
        books = books.filter(language__google_code__iexact=request.language)
    docs = {
        row.book_id: row
        for row in BookDiscovery.objects.filter(book__in=books, version=lexicon.VERSION).defer(
            "forms",
        )
    }
    # A completed image-only index has no vectors and needs no further build.
    ready = dict(
        BookMeaningIndex.objects.filter(
            book__in=books,
            model_revision=runtime.REVISION,
            chunking_version=index.CHUNKING_VERSION,
        ).values_list("book_id", Length("vectors")),
    )
    items = []
    for book in books:
        doc = docs.get(book.pk)
        item = Item(
            "b:" + book.code,
            book.title,
            book.author.name,
            book.language.google_code if book.language else "",
            book=book,
            lexical_failed=bool(doc and not doc.length),
            digest=doc.digest if doc else "",
            length=doc.length if doc else 0,
            vector=bool(ready.get(book.pk)),
            full=bool(ready.get(book.pk)),
        )
        if reader and reader.matches(item):
            continue
        if queue:
            if doc is None:
                index.BUILDER.request_discovery(book)
            elif book.pk not in ready:
                index.BUILDER.request(book)
                item.semantic_failed = index.BUILDER.status(book)["state"] == index.FAILED
        items.append(item)
    return items


def _catalog(request: Search, items: list[Item]) -> None:
    folder = calibre.library_dir()
    if not folder:
        raise calibre.CalibreReadError("Disconnected")
    entries = store.snapshot(folder)
    by_id = {}
    for key, entry in entries.items():
        record = entry.record
        code = record.language_code() or next(iter(record.languages), "")
        if request.language and request.language.lower() != code.lower():
            continue
        signature = (
            f"{folder.resolve()}:{record.library_uuid}:{record.book_uuid}:{key}:{entry.signature}"
        )
        item = Item(
            "c:" + hashlib.sha256(signature.encode()).hexdigest(),
            record.title,
            record.author,
            code,
            record=record,
        )
        by_id[key] = item
        items.append(item)
    with store.connect(folder) as db:
        for row in db.execute(
            "SELECT id,signature,metadata IS NOT NULL,summary IS NOT NULL,error,description"
            " FROM books",
        ):
            key, sig, meta, full, error, description = row
            if (
                (item := by_id.get(key))
                and entries[key].signature == sig
                and entries[key].description == description
            ):
                item.vector = bool(meta)
                item.full = bool(full)
                item.semantic_failed = bool(error)
        for key, sig, segment, length, digest in db.execute("SELECT * FROM documents"):
            if (item := by_id.get(key)) and sig == lexicon.VERSION + entries[key].signature:
                item.segment, item.length, item.digest = segment, length, digest
                item.lexical_failed = not length


def collect(
    user: Any,
    request: Search,
    exclude: int | None = None,
    *,
    queue: bool = True,
) -> tuple[list[Item], list[str]]:
    items = []
    coverage = []
    reader = ReaderEdition(Book.visible_to(user).get(pk=exclude)) if exclude is not None else None
    if request.source != "calibre":
        imports = _imported(user, request, reader, queue)
        items.extend(imports)
        coverage.append(_coverage("Lexiflux", imports))
    if request.source != "lexiflux" and calibre.available():
        records: list[Item] = []
        try:
            if queue:
                catalog_index.WORKER.start()
            _catalog(request, records)
        except (sqlite3.Error, OSError, calibre.CalibreReadError, ValueError):
            coverage.append("Calibre is disconnected or its index is unavailable.")
            if reader:
                records.clear()
        else:
            if reader:
                records = [item for item in records if not reader.matches(item)]
            coverage.append(_coverage("Calibre", records))
        items.extend(records)
    elif request.source == "calibre":
        coverage.append("Calibre is unavailable.")
    return items, coverage


def _import_forms(items: list[Item]) -> Iterator[tuple[str, str, Item, int]]:
    imports = {item.book.pk: item for item in items if item.book and item.length}
    rows = BookDiscovery.objects.filter(book_id__in=imports, version=lexicon.VERSION)
    for row in rows.iterator(chunk_size=8):
        for form, count in json.loads(zlib.decompress(row.forms)).items():
            yield lexicon.normalize(form), form, imports[row.book_id], count


def _fuzzy_ranges(pattern: str) -> Iterator[tuple[str, str]]:
    """Seek to the spelling first, then widen to progressively shorter prefixes."""
    end = chr(0x10FFFF)
    yield pattern, pattern + end
    while pattern:
        shorter = pattern[:-1]
        # Skip the inner range already visited, including all its segments.
        yield shorter, pattern
        yield pattern + end, shorter + end
        pattern = shorter


def _catalog_forms(
    items: list[Item],
    pattern: str,
    wanted: set[str],
    *,
    fuzzy: bool,
) -> Iterator[tuple[str, str, int, bytes]]:
    if not items or not calibre.available() or not (folder := calibre.library_dir()):
        return
    if any(i.record and i.record.library != folder for i in items):
        return
    with store.connect(folder) as db:
        sql = "SELECT lookup,form,segment,postings FROM vocabulary "
        if fuzzy and pattern:
            for low, high in _fuzzy_ranges(pattern):
                yield from db.execute(
                    sql + "WHERE lookup>=? AND lookup<? ORDER BY lookup",
                    (low, high),
                )
        elif pattern:
            prefix = regex.split(r"[*?]", pattern)[0]
            yield from db.execute(
                sql + "WHERE lookup>=? AND lookup<? LIMIT ?",
                (prefix, prefix + chr(0x10FFFF), MAX_INSPECTED + 1),
            )
        elif wanted:
            yield from db.execute(
                sql + "WHERE lookup IN (" + ",".join("?" * len(wanted)) + ")",
                tuple(wanted),
            )


def _add_matches(records: dict[int, Item], segment: int, blob: bytes, form: str) -> int:
    matched = 0
    for doc, count in lexicon.unpacked(blob):
        if (item := records.get(doc)) and item.segment == segment:
            item.counts[form] = count
            matched += 1
    return matched


def _lookup_imports(
    items: list[Item],
    pattern: str,
    matches: Callable[[str], bool],
    *,
    fuzzy: bool,
) -> tuple[Counter[str], bool]:
    forms: Counter[str] = Counter()
    inspected = 0
    for key, form, item, count in _import_forms(items):
        # Imported dictionaries have no lookup order. Keep checking exact keys
        # after the fuzzy budget runs out, without running more edit comparisons.
        if pattern and key != pattern:
            inspected += 1
            if inspected > MAX_INSPECTED:
                if fuzzy:
                    continue
                break
        if matches(key):
            item.counts[form] = count
            forms[form] += 1
    return forms, inspected > MAX_INSPECTED


def _lookup(items: list[Item], request: Search, wanted: set[str]) -> tuple[Counter[str], bool]:
    pattern = lexicon.normalize(request.vocabulary)
    if pattern and not request.edits and "*" not in pattern and "?" not in pattern:
        wanted, pattern = {pattern}, ""
    fuzzy = (
        regex.compile(f"(?:{regex.escape(pattern)}){{e<={request.edits}}}")
        if pattern and request.edits
        else None
    )

    def matches(key: str) -> bool:
        if not pattern:
            return key in wanted
        if fuzzy:
            return key == pattern or bool(fuzzy.fullmatch(key))
        return fnmatchcase(key, pattern)

    forms, partial = _lookup_imports(items, pattern, matches, fuzzy=bool(fuzzy))
    records = {i.record.id: i for i in items if i.record and i.length}
    rows = _catalog_forms(list(records.values()), pattern, wanted, fuzzy=bool(fuzzy))
    inspected = 0
    for key, form, segment, blob in rows:
        # The first ordered fuzzy range returns every exact segment first.
        if pattern and key != pattern:
            inspected += 1
            if inspected > MAX_INSPECTED:
                partial = True
                break
        if not matches(key):
            continue
        if matched := _add_matches(records, segment, blob, form):
            forms[form] += matched
    return forms, partial


def _frequencies(item: Item, groups: list[Group]) -> list[int]:
    """Count each attested form once per group, excluding incomplete alternatives."""
    keys = {word: lexicon.normalize(word) for word in item.counts}
    present = set(keys.values())
    evidence: set[str] = set()
    frequencies = []
    for group in groups:
        matched = {token for parts in group if parts <= present for token in parts}
        evidence.update(matched)
        frequencies.append(sum(n for word, n in item.counts.items() if keys[word] in matched))
    for word, key in keys.items():
        if key not in evidence:
            del item.counts[word]
    return frequencies


def _lexical(items: list[Item], groups: list[Group], *, required: bool) -> dict[str, float]:
    """BM25 using only the authorized, language-filtered documents."""
    docs = [i for i in items if i.length]
    if not docs or not groups:
        return {}
    avg = sum(i.length for i in docs) / len(docs)
    scores = defaultdict(float)
    frequencies = {item.key: _frequencies(item, groups) for item in docs}
    for group in range(len(groups)):
        df = sum(counts[group] > 0 for counts in frequencies.values())
        idf = math.log(1 + (len(docs) - df + 0.5) / (df + 0.5))
        for item in docs:
            tf = frequencies[item.key][group]
            if tf:
                scores[item.key] += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * item.length / avg))
    if required:
        return {key: score for key, score in scores.items() if all(frequencies[key])}
    return scores


def _import_scores(items: list[Item], query: np.ndarray) -> dict[str, float]:
    scores = {}
    for item in items:
        if (
            item.book
            and item.vector
            and (loaded := index.load_index(item.book))
            and len(loaded.vectors)
        ):
            matrix = loaded.vectors
            parts = [
                matrix,
                *np.array_split(matrix, min(len(matrix), catalog_index.SECTIONS)),
            ]
            centroids = np.stack([x.mean(axis=0) for x in parts])
            similarities = (centroids @ query) / np.maximum(
                np.linalg.norm(centroids, axis=1),
                1e-12,
            )
            scores[item.key] = float(
                0.45 * similarities[0]
                + 0.30 * np.sort(similarities[1:])[-3:].mean()
                + 0.25 * np.sort(matrix @ query)[-8:].mean(),
            )
    return scores


def _catalog_scores(
    items: list[Item],
    candidates: list[Item],
    query: np.ndarray,
) -> dict[str, float]:
    records = {i.record.id: i for i in items if i.record and i.vector}
    if not records:
        return {}
    if not calibre.available() or not (folder := calibre.library_dir()):
        raise calibre.CalibreReadError("Disconnected")
    with store.connect(folder) as db:
        db.execute("BEGIN")
        matches = []
        for row in db.execute("SELECT * FROM books WHERE metadata IS NOT NULL"):
            item = records.get(row["id"])
            if (
                item
                and item.record
                and item.record.library == folder
                and store.fingerprint(item.record) == row["signature"]
            ):
                matches.append(catalog_search.score(row, query))
        # Use unranked copies only to establish identity. Rerank the strongest
        # eligible record per edition and leave all copies available to fusion.
        editions = _editions(candidates)
        shortlist: dict[int, catalog_search.Match] = {}
        for match in sorted(matches, key=lambda m: -m.score):
            shortlist.setdefault(editions[records[match.key].key], match)
            if len(shortlist) >= catalog_search.SHORTLIST:
                break
        for match in shortlist.values():
            if match.full_text:
                catalog_search.rerank(db, match, query)
    scores = {}
    for match in shortlist.values():
        item = records[match.key]
        item.description = match.description
        scores[item.key] = match.score
    return scores


def _semantic(
    items: list[Item],
    candidates: list[Item],
    query: np.ndarray,
    coverage: list[str],
) -> dict[str, float]:
    scores = {}
    try:
        scores.update(_import_scores(items, query))
    except (DatabaseError, OSError, RuntimeError, ValueError, IndexError):
        coverage.append("Lexiflux: meaning search unavailable.")
    try:
        scores.update(_catalog_scores(items, candidates, query))
    except (sqlite3.Error, OSError, RuntimeError, ValueError, IndexError):
        coverage.append("Calibre: meaning search unavailable.")
    return scores


@dataclass
class _Ranking:
    request: Search
    items: list[Item]
    words: set[str]
    lexical: dict[str, float]


def _ranking(
    items: list[Item],
    request: Search,
    coverage: list[str],
) -> _Ranking:
    required = _groups(request)
    words = {lexicon.normalize(t) for t in lexicon.tokens(request.query)}
    groups = required or [
        [{form} for form in inflections(word, request.language.lower())]
        for word in sorted(words)[:24]
    ]
    if groups or request.vocabulary:
        try:
            wanted = {token for group in groups for parts in group for token in parts}
            forms, truncated = _lookup(items, request, wanted)
        except (sqlite3.Error, OSError, ValueError, zlib.error):
            coverage.append("Partial lexical results. Index unavailable.")
            forms, truncated = Counter(), True
        if request.vocabulary:
            key = lexicon.normalize(request.vocabulary)
            top = nlargest(
                MAX_FORMS,
                forms.items(),
                key=lambda pair: (lexicon.normalize(pair[0]) == key, pair[1]),
            )
            coverage.append(
                "Attested forms (documents): "
                + (", ".join(f"{w[:60]} ({n})" for w, n in top) or "none found"),
            )
            if truncated:
                coverage.append("Partial scan. Try a longer prefix.")
            return _Ranking(request, [], words, {})
    lexical = _lexical(items, groups, required=bool(required))
    if required:
        items = [item for item in items if item.key in lexical]
    return _Ranking(request, items, words, lexical)


def _plot_queries(request: Search, items: list[Item]) -> dict[str, str]:
    if not request.query or request.vocabulary or request.terms:
        return {}
    available = {item.language.lower() for item in items}
    queries = {}
    for entry in request.translations:
        code, _, text = entry.partition(":")
        code, text = code.strip().lower(), text.strip()
        if code in available and code and 0 < len(text) <= MAX_QUERY:
            queries[code] = text
    return queries


def _rankings(items: list[Item], request: Search, coverage: list[str]) -> list[_Ranking]:
    translations = _plot_queries(request, items)
    if not translations:
        return [_ranking(items, request, coverage)]
    # Keep the original query for books in all other languages, including unknown ones.
    groups: dict[str, list[Item]] = defaultdict(list)
    for item in items:
        language = item.language.lower()
        groups[language if language in translations else ""].append(item)
    rankings = []
    for code, group in groups.items():
        local = request
        if code:
            local = request.model_copy(update={"language": code, "query": translations[code]})
        rankings.append(_ranking(group, local, coverage))
    return rankings


def _embed_queries(
    rankings: list[_Ranking],
    timeout: float,
    coverage: list[str],
) -> dict[str, np.ndarray]:
    queries = list(
        dict.fromkeys(
            r.request.query for r in rankings if r.request.query and any(i.vector for i in r.items)
        ),
    )
    if not queries:
        return {}
    try:
        vectors = index.embedder_factory().embed(
            [runtime.QUERY_PREFIX + query for query in queries],
            min(20, timeout),
        )
        return dict(zip(queries, vectors, strict=True))
    except (OSError, sqlite3.Error, RuntimeError, TimeoutError, ValueError):
        coverage.append("Meaning search unavailable. Showing text and metadata matches.")
        return {}


def discover(
    user: Any,
    request: Search,
    exclude: int | None = None,
    timeout: float = 20,
) -> tuple[list[Item], list[str]]:
    items, coverage = collect(user, request, exclude)
    rankings = _rankings(items, request, coverage)
    if request.vocabulary:
        return [], coverage
    candidates = items
    if request.source == "calibre" and any(r.items for r in rankings):
        # An accessible import can link editions and supply a destination, never evidence.
        imports, _ = collect(user, Search(source="lexiflux"), exclude, queue=False)
        candidates = [*candidates, *imports]
    vectors = _embed_queries(rankings, timeout, coverage)
    combined = []
    editions = _editions(candidates) if len(rankings) > 1 else {}
    for ranking in rankings:
        vector = vectors.get(ranking.request.query)
        semantic = {} if vector is None else _semantic(ranking.items, candidates, vector, coverage)
        hits = _fuse(
            ranking.items,
            ranking.words,
            ranking.lexical,
            semantic,
            bool(request.query or request.terms.strip()),
        )
        if len(rankings) == 1:
            return merge(hits, candidates)[:TOP], coverage
        # Keep exact title/author hits first. Interleave local ranks with BM25 as tie-breaker.
        seen = set()
        for item in hits:
            edition = editions[item.key]
            if edition in seen:
                continue
            seen.add(edition)
            priority = _metadata_priority(item, ranking.words)
            combined.append(((-priority, len(seen), -ranking.lexical.get(item.key, 0)), item))
    combined.sort(key=lambda pair: pair[0])
    return merge([item for _, item in combined], candidates)[:TOP], coverage


def _metadata_priority(item: Item, words: set[str]) -> int:
    if not words:
        return 0
    title = set(map(lexicon.normalize, lexicon.tokens(item.title)))
    author = set(map(lexicon.normalize, lexicon.tokens(item.author)))
    if words in (title, author):
        return 2
    return int(words.issubset(title | author))


def _fuse(
    items: list[Item],
    words: set[str],
    lexical: dict[str, float],
    semantic: dict[str, float],
    require_match: bool,
) -> list[Item]:
    metadata = {}
    for item in items:
        evidence = []
        if priority := _metadata_priority(item, words):
            metadata[item.key] = priority
            evidence.append("Matched title or author")
        if item.key in semantic:
            evidence.append("Full text similarity" if item.full else "Metadata similarity")
        if item.counts:
            evidence.append(
                "In book: " + ", ".join(f"{w[:50]} × {n}" for w, n in item.counts.most_common(8)),
            )
        if item.description:
            evidence.append(item.description)
        if evidence:
            item.evidence = ". ".join(evidence)
    score: dict[str, float] = defaultdict(float)
    # A strong single-language match can lack word overlap in translation.
    # Keep the first few ranks influential even in a short candidate list.
    for ranking in (lexical, semantic):
        for rank, key in enumerate(sorted(ranking, key=lambda x: -ranking[x]), start=1):
            score[key] += 1 / (3 + rank)
    # A title hit must survive even when only incidental hits have both indexes.
    ranked = sorted(items, key=lambda i: (-metadata.get(i.key, 0), -score.get(i.key, 0)))
    if require_match:
        ranked = [i for i in ranked if i.key in score or i.key in metadata]
    return ranked
