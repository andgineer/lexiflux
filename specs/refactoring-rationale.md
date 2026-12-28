# Why refactor Lexiflux

Companion to the [implementation plan](plans/refactoring.md). Stage numbers match.
References describe the source at `3ce5147aa`. After a move, follow the named
behavior and tests.

## Scope and evidence

Two fresh Astra 6.3 sessions reviewed the Django and Vue code. The second checked
the first review against specifications, callers and tests. Targeted existing
suites passed 124 Python and 300 frontend tests. Six additional temporary probes
demonstrated the failures described below. They were diagnostic tests that
passed when the defect appeared. Each fix needs a permanent regression asserting
the desired behavior. The full repository suite was outside the review.

Priorities are privacy and correctness, then waiting time and unnecessary work,
then maintenance. Success means fewer places to change a rule, an explicit owner
for mutable state, and independently testable behavior. Count lines only to find
places worth examining. Avoid changing a public API merely to relocate code.

## 01–03. Ownership, author identity and import cleanup

**Reproduced.** A valid token for an ORM-created account with an empty email
produced HTTP 200 and a public book with no owner. Normal signup requires an
email. This is an edge case with a serious consequence. The token already
identifies a user. Converting that identity to a string introduces an ambiguity
because the loader treats a missing owner as a request for public import.
The web path already protects against this in `views/import_views.py` at
`_created`. Preserve the loader's intentional public CLI behavior.

**Reproduced.** Two existing authors named alike plus a Calibre metadata override
produced HTTP 500 and left an ownerless book with pages. Author names are
nonunique. The editor explicitly handles that in `views/library_views.py`
at lines 114–116. The base loader, Calibre and look-inside use
`get_or_create(name=...)`, which raises on multiple matches. A failure during
base author lookup occurs before book creation. The orphan arises when a later
override fails. Choosing the same first match as the editor is deterministic
and avoids merging two people who happen to share a name.

**Inspected.** In `views/calibre_views.py` lines 205–330 the multipart and JSON
paths duplicate loader selection, title, author, language and save rules.
JSON cleanup runs only after successful import. Multipart cleanup can be missed
when writing or constructing the loader fails. Current loaders read during
construction, so premature deletion was not established as a general failure.
One scoped resource lifetime and one database operation cover both transports.
The ordinary web importer already cleans partial books and look-inside already
uses a transaction. Keep their different job semantics.

## 04. Image identity and legacy books

**Reproduced.** The URL loader mapped both `/a/logo.png` and `/b/logo.png` to
`logo.png`. Two successful downloads produced duplicate rows. Rendering then
raised `BookImage.MultipleObjectsReturned`. See `ebook/book_loader_url.py`
lines 252–345 and `views/reader_views.py` lines 55–75 and 159–175.

Sanitized basenames lose directories and query information. A suffix lookup
can also confuse two legitimate EPUB paths. Exact paths should win. If old
data lost the distinction, a missing picture is safer than an arbitrary image
or unreadable text. A blanket uniqueness migration cannot reconstruct the lost
mapping. First prevent new collisions and handle existing ones safely. Revisit
a database constraint only with an explicit legacy-data strategy.

## 05. Time to first readable page

**Reproduced at the store boundary.** With Alice cached and another book's text
request held open, Alice's last page was immediately readable but
`library.open()` remained pending until the other request was released.
`ReaderView.vue` lines 230–278 awaits this promise on a fresh direct route.
`stores/library.ts` lines 75–91 awaits refresh and resume. `books/books.ts`
lines 100–141 processes kept books in sequence, including eligible pictures.

The [offline contract](offline.md) keeps old text readable during renewal.
Measure success by whether the target page opens before the unrelated request
resolves. A local miss cannot establish that a server book is absent. Preserve
that distinction and continue enforcing reader identity and access changes.

## 06. Anki authentication has two writers

**Reproduced with the fake backend.** A first login opened the store. A second
login for the same account saved a different key. After the next successful
sync the database again contained the first key. The UI explicitly offers
relogin in `settings/AnkiView.vue`. In `anki/accounts.py` lines 373–391 and
434–439 the store stays open. In `anki/store.py` lines 606–656 the cached key
wins and a successful sync persists it. Rejection can also clear the account's
newer key. If the old key was already discarded, the same failure need not occur.

Clearing a cache alone leaves a race with in-flight work. Coordinate key changes
with the store and registry. The success criterion is that after the new login
completes, no earlier sync can restore or delete its credentials. Preserve the
[Anki login rules](anki.md), particularly password disposal.

## 07–08. Exports represent a point in time

**Reproduced.** A one-word CSV contained the expected row. Looking up that word
again and replaying the same completed ID returned a header-only CSV claiming
one word. `views/words_export.py` lines 234–255 reuses the old count and cutoff
while querying live rows. `TranslationHistory` stores one row per user, source
language and term. Another lookup moves that row beyond the cutoff. The frontend
can repeat the POST automatically when its job disappears. The existing restart
test in `tests/test_words_export.py` leaves history unchanged.

There are two distinct guarantees. A new export needs one consistent selection
for counting and formatting. A retry needs the completed result. Re-running the
query cannot recover previous translations or deleted rows. APKG construction
also generates fresh IDs. Retaining the original bytes guarantees exact replay.
Use one artifact per user and export, even for a language group. Keep the
[15-minute retention rule](anki.md) separate from permanent export history.
Limit access to the owner and remove the bytes when the app acknowledges receipt.

The proposed durable artifact adds a migration and temporary storage. Keep
blobs out of ordinary history queries. Once bytes are gone, an explicit expiry
message avoids silent reconstruction or an endless retry. Preserve the distinction
between a missing transient job and an expired completed export. Never issue a
second AnkiConnect operation for a recorded completion. This does not promise
exactly-once delivery across a crash inside an external service call.

## 09–10. Lexical requests and history

**Confirmed by inspection.** Inline translation, streaming articles, pronunciation
and follow-ups repeat parts of selection resolution in `views/lexical_views.py`.
The GET schema permits omitted IDs, yet some handlers assert their presence.
`language/term_context.py` lines 99–111 indexes the sentence map using selection
endpoints. A stale endpoint can raise KeyError. Middleware already converts
ValueError and missing database objects to 400. Focus on the uncovered inputs.
A common resolver should enforce access and selection bounds without making
pronunciation pay for unrelated translation work.

**Confirmed by inspection.** In `_remember`, two workers can read the same count,
increment it and save the same successor. Saving a stale object may also replace
a newer passage. The background LLM writer already checks the lookup timestamp.
Keep that guard and make the foreground update safe as well. Two completed
lookups must add two to the count. Every translation must stay paired with
its own passage and language. See [inline translation](inline-translation.md).

## 11. Cost of a single reading move

**Confirmed by inspection.** `stores/session.ts` lines 43–56 turns keyed events
into a counter. The watcher in `stores/library.ts` calls `readDevice()`.
`places/place.ts` lines 184–192 and 354–413 enumerates places and runs a
sequential read-write transaction per saved place. A notification also reloads
book metadata. It does not read every page body. The operation count is clear
from the code. No device latency benchmark was performed.

Use transaction counts as the acceptance measure. With 100 saved places, a
single move should have the same order of storage work as with one. Full reads
remain useful for startup and recovery. Keep local durability and retry logic
outside the library presentation layer.

## 12–14. Anki formatting, transport and collection ownership

**Observed duplication.** `anki/instant.py` lines 21–36 and `anki/anki_common.py`
lines 10–45 compose the same three card faces. Only instant handles incomplete
historical context. CSV also assumes all markers exist. Share the context parser
and card text where applicable. Keep CSV columns, APKG packaging, AnkiConnect
payloads and collection writes in their own adapters.

**Architecture.** The 1,102-line `anki/store.py` includes a pylib adapter,
scheduling, authentication, takeover ranking, field updates and media naming.
The existing backend protocol is a natural seam. Note classification can be
tested without scheduling a sync. Keep one coordinator responsible for the
collection, locks and cancellation. Splitting ownership of these resources
would make the relogin race harder to reason about.

## 15–17. Chat and reader presentation

**Confirmed by inspection.** `reader/bookChat.ts` spans 766 lines. It owns
requests and state while querying a Vue component by CSS selector. In
`renderTurns()` it clears the turn container, rebuilds earlier replies and
reattaches listeners on progress and state updates. This can discard focus
or selection in an earlier reply. It does not recreate the entire pane on
every stream event. Keyed turns let Vue retain unchanged elements. Preserve
escaping and the [spoiler rules](book-chat.md) throughout the conversion.

`ReaderView.vue` has 1,185 lines, roughly 420 of them style rules. The actionable
overlap is repeated controls across layouts and book startup mixed with
component wiring. Keep layout differences visible. A shared control is useful
when one behavior change reaches all layouts. A single composable should own
startup and teardown so navigation cannot leave a stale listener behind.

## 18. Reading position is a reliability boundary

The 664-line `places/place.ts` combines redundant storage, local history,
server exchange and conflict handling. Separate the I/O while keeping sequence
and merge invariants together. The [reading-point specification](reading-point.md)
explicitly requires retries after refusals, including repeated failures.
The second review rejected treating a 404 as permission to stop or discard
a place. Preserve that policy, the second local copy and recovery after restore.
The randomized model and browser tests are more important than a line-count goal.

## 19–21. Lower-risk module boundaries

- **Wiktionary, 782 lines.** HTTP and cache behavior change for different reasons
  from spelling, ranking or HTML escaping. Isolating those edges lets fixtures
  test lookup policy without the network.
- **Book chat tools, 677 lines.** Literal matching and vector ranking have
  different inputs and failure modes. The registry should describe and dispatch
  tools. Keep common result formatting and spoiler policy consistent.
- **Django models, 1,138 lines.** This is mostly a collection of distinct domain
  types. Keeping imports stable and avoiding schema churn matters more than
  making each file short. Schedule it last so the earlier bug fixes have stable
  locations and focused diffs. A new migration from moving declarations alone
  signals an unintended change.

## Exclusions and review criteria

The review did not establish a normal page-text editor that leaves word slices,
sentence maps and embeddings stale. The library editor changes metadata and
the URL importer rewrites image attributes. Treat arbitrary text replacement
as a future invalidation requirement if that feature is introduced. Avoid a
speculative indexing rewrite in this plan.

Short repeated CSS, imports and similar configuration blocks alone do not
justify shared abstractions. Prefer a function for a shared rule, a component
for shared UI, and an existing interface for a replaceable dependency. Each
stage should leave one clear owner for the behavior it changes. Review the
regression tests, diff and green main commit before accepting the next stage.
