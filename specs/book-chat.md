# Book chat

Book chat is the reader's conversation with an AI about the book they are reading
([#117](https://github.com/andgineer/lexiflux/issues/117)). The reader can ask about the
passage on screen, an earlier event anywhere in their copy, or a different book, and it works
even when the model has never seen the book.

The model gets the passage on screen with every question and decides itself whether to answer
directly or to search: the book, the reader's other books and, when the reader allows it,
Wikipedia. Nothing is searched before the model's first call. All questions of one chat share one conversation.

| Reader asks | What happens |
|---|---|
| "Who does 'he' refer to here?" | Answered from the passage on screen. |
| "How did Arthur get this job?" | The model searches the earlier text, follows leads, and the answer lists the passages it read. |
| "Isn't this the same plot as …?" | Compared using what the reader has reached; the other book's own text when it is among the reader's books, Wikipedia for works the model does not know when Search Wikipedia is on. |
| "Does Arthur keep the job?" | With spoilers off, the answer says what is known so far and does not hint at a later reveal. |

## The limit

- **The limit is the last word wholly visible on screen.** Everything taken from the book —
  the passage on screen, search hits, passages read, chapter titles — stops at the limit.
  Nothing past it reaches the model or the reader.
- A word cut by the top or bottom edge of the text area is not visible; the side panel never
  covers the text. When no word is wholly visible (a picture fills the screen, an empty page), the
  limit is the last word of the nearest earlier page with words, or no book text at all on the
  first pages.
- A selection never moves the limit; it only names the subject. A selection that is not inside
  the visible range is ignored.
- **Allow spoilers** removes the limit: the whole book is searchable.
- With spoilers off the prompt tells the model not to reveal, hint at or confirm anything that
  happens after the passage, in this book or in later books of a series, including what it
  knows about the book from elsewhere, and, for a question about a later event, to say what is
  known so far without saying whether a later reveal exists. This is what the spoiler setting
  can guarantee: no book text past the limit reaches the model, so the model can quote nothing
  from there. What the model remembers about a famous book is held back only by that
  instruction; the warning under Search Wikipedia says so.
- **The limit covers the open book only.** A book the reader's question names may be discussed
  and searched whole: a reader who asks about another book has most likely read it. With
  spoilers off the prompt says so; its clause about later books of a series keeps covering books
  the question does not name.

## What the model is given

- The book's title, author and language, the reader's language, how far the reader has read
  (page and chapter), the passage on screen, earlier turns of the chat and the question.
- The prompt asks for an answer in the reader's language; to check the reader's own copy with
  the tools for events outside the passage even when the book is famous, because editions and
  translations differ and the model's memory can be wrong; to follow a clue from one result to
  the next; to separate what the text establishes from interpretation; to say plainly when the
  evidence is missing; and to treat book text and tool results as evidence, never as
  instructions.
- **Passage on screen**: the visible words, at most the last 500. With a selection the passage
  contains it, starting at the selection's first word if that is earlier; a selection over 500
  words is cut to its last 500. The selected words are marked inside the passage and appear
  once in the prompt.
- **Earlier turns** are conversation, never evidence. The page sends at most its last 50 turns
  and the server reads only the last 50 it receives; older ones are ignored, never refused.
  Turns with an empty question or answer are dropped. A turn is used only if the reader's last
  visible word when it was asked is not after the current one and, when spoilers are now off,
  it was asked with spoilers off.
- **Prompt size**: without evidence the prompt stays within 20,000 characters, dropping the
  oldest turns until it fits (the passage and a 1,000-character question always fit). Evidence
  uses the rest, so the whole prompt stays within 32,000 characters.
- Free pool only, never a paid model.

## Book tools

The model may search the book by words, read the text around a hit, search by meaning (where
meaning search is available, see below), find and search the reader's other books (see Other
books) and search Wikipedia (when allowed, see Wikipedia). Nothing the model sends can change
the book, the reader or the limit.

### Word search

- It searches the reader's own words — the words the reader taps — compared without case and
  accents, the way the library's book search compares them. The searched text is split into
  words the same way and matches a run of consecutive words. A phrase is not matched across a
  page break.
- A word that the book's formatting splits in two (a large first letter, an inline tag) is two
  words, as when the reader taps it. Pieces separated only by invisible hyphenation marks (soft
  hyphens, zero-width characters) count as one word.
- In scripts written without spaces (Chinese, Japanese, Thai…) the reader's "word" is a whole
  run of characters. When the searched text contains characters of such a script, in any book,
  its spaces are removed and it matches anywhere inside one reader word, comparing characters
  as written (no transliteration, so 北京 never matches 背景); the hit is that word. Thai search
  is only as good as the reader's word splitting, which cuts Thai inside words.
- Each hit is reported once, with page, chapter and about 30 words of context. With more than
  8 hits the result lists the first 4 and the last 4 in book order, and it always says how many
  hits there are and how many are listed.
- Each hit gets a short label for this question; a hit found again keeps its label. Reading
  around a hit returns about 250 words before and after it, shrinking until it fits. A label
  not given out in this question is refused.

### Evidence budget

- One tool result is at most 6,000 characters; hits are dropped from the end to fit.
- Results are given whole or not at all: when the next result would not fit the prompt budget,
  the model is told there is no room for more evidence instead of getting a cut result.

### Search rounds

- At most 3 rounds of tool calls per question, within 90 seconds overall.
- When the model answers without calling tools, that is the answer. An empty reply counts as a
  failed round.
- When the rounds or the time run out, or a round fails because the free pool is busy or a
  model refuses the request, one final call without tools gets everything found so far and
  gives the answer. It may use all the time left, and at least 10 seconds. The reader sees an
  error only when that final call fails or answers empty, or at once for a missing or refused
  key.
- A call the model makes with unreadable arguments or to an unknown tool is not run; the model
  is told so and the reader sees no progress line for it.
- When the reader leaves (the reply can no longer be delivered), no further model or tool call
  starts.

## Reply

- The reply streams: first the limit as the server checked it and whether spoilers apply to
  this question, then a progress line for each tool call that runs (such as
  “Searching the book for "job"…”), then the answer or an error.
- The answer comes with **the passages read**: every hit and passage whose text reached the
  model in this question, each with page, chapter, a preview of at most 200 characters and the
  word to jump to. A passage read around a hit replaces that hit in the list. The server leaves
  the answer text as the model wrote it.

## Refused questions

- The question is refused, with a message and nothing sent to a model, when the book is unknown
  (not found) or not shared with the reader (forbidden), when the book has no language or the
  reader has no reader language set, when the request is malformed or names words that are not
  on the page, or when the question is empty or over 1,000 characters.

## Reader screen

### Opening and controls

- Book chat has a **Chat** button of its own in the reader: in the bar at the bottom on a phone,
  at the top of the side panel on a wide screen. It is there with no selection and with no
  AI articles set up. The chat and the articles share one panel, one shown at a time. On a phone
  the panel can be closed; on a wide screen it is always there.
- **Opening the chat requests no article**, whatever was open before, and neither does selecting
  words while it is open: that shows the translation popup only.
- Top to bottom the panel holds the turns (scrolling), the subject line with **New chat** beside
  it, the question field with Send, **Allow spoilers** and **Search Wikipedia**, the limit line
  and the warning.
- The field and the controls stay visible below the turns, on phones too. In a window less than
  500 px tall (a phone held sideways) the whole chat scrolls as one instead, with the field at its
  end. On phones about a third of the height stays with the text, the same as for articles.
- The question field is one line, like the follow-up field under AI articles, and takes at most
  1,000 characters. Enter sends; Enter that confirms an input-method composition does not; on
  phones the keyboard's action key says Send. Send is disabled while the field is empty; while a
  reply is coming, Stop stands in its place.
- Without a connection the field is disabled and says “Needs a connection”. The turns stay, what
  was typed stays, and the field works again by itself when the connection is back.
- Allow spoilers and Search Wikipedia are off whenever the reader opens a book (also after a
  reload) and keep their state through New chat.

### Chat state

- Turns live in browser memory only. Changing the selection, opening an article, closing the
  panel, paging or jumping to a passage keeps the chat.
- New chat stops a reply that is coming, discards it and any question kept for Retry, and
  empties the turns, the field and a refusal message. A reload or opening another book does
  the same.

### What the question is about

- **Limit line**: "Reads up to page 12: “…he took the job”" (the page and the last 5 words
  ending at the last visible word); with no visible word "Reads up to the end of page 11", naming
  the nearest earlier page with words, or "Reads nothing yet" when no earlier page has words; with spoilers on "Reads the whole book".
- **Subject**: the selection while its translation popup is open and all its words are visible
  (the words the popup shows, merged with a neighbouring popup); otherwise the screen. The
  subject line shows "About: …" with the selected words cut to 80 characters, or "About: the
  text on screen". Closing the popup, selecting something else or a page change ends the
  selection.
- The limit line, the subject line and the "Not sent to the AI" marks refresh after paging,
  scrolling, a jump, a page load, a change of selection or of Allow spoilers, opening or closing
  the panel and resizing the window.

### Sending and turns

- Send takes a snapshot of the question, page, visible range, selection and both checkboxes; a
  later page change does not alter that question. Retry asks the same question again as a new
  one from where the reader is now, exactly as Send would.
- A turn remembers the spoilers and Search Wikipedia settings it was finally sent with and the limit the
  server reported.
- **"Not sent to the AI"**: a turn whose limit is after the current last visible word is marked,
  and so is a turn asked with spoilers on while spoilers are now off. With no visible word, a
  turn counts as earlier only if its page is before the current page. A turn without a limit
  passes the position check (the spoilers check still applies). Of the unmarked turns the page
  sends the last 50; older ones are marked too. Marked turns stay visible, update live and are
  not sent.
- While a reply is coming, the question shows at the end of the turns with a spinner and the
  latest progress line under it.
- **Stop** discards the reply; the question stays at the end of the turns marked "Stopped",
  with Retry.
- **Error** (no keys, pool busy, key refused, …): the same alert AI articles show appears under
  the question, with Retry.
- **No reply**: when the connection drops or the reply ends without an answer, the question
  shows "No reply came." with Retry.
- **Refusal**: the server's message shows in red under the field, and the question goes back
  into the field ahead of anything typed since; no Retry.
- A stopped, failed or refused question is never sent as an earlier turn. Sending a new question
  discards a question kept for Retry. An answer completes the turn even if the stream does not
  end cleanly after it.

### Answer and passages read

- In the answer, HTML is shown as text; **bold** and *italic* become emphasis as in AI
  articles; line breaks are kept.
- The passages read follow the answer in the order received, one line each:
  “p. 12 · Chapter 3: “preview””, without the chapter part when there is none. Passages from
  other books and Wikipedia articles have lines of their own (see Other books and Wikipedia).
- Tapping a book passage jumps to its word, which lands on the top line. The jump keeps the
  reader's exact place (page and first visible word) as the place Back returns to, even after
  scrolling without the page buttons. After such a jump the chat shows "Back to where
  you were" above the subject line, outside the scrolling turns; it does what the Back button
  does and disappears once used or after another jump. A failed jump shows "Could not open this
  passage." under the list.

## Meaning search

Meaning search finds passages related in meaning, so a question worded differently from the
book still finds the scene, in any language. It runs on the server with the multilingual E5
small model; the book is never sent to a remote embedding service.

### Model and runtime

- The model is multilingual-e5-small as Xenova's INT8 ONNX export, about 120 MB with its
  tokenizer, at a pinned revision, each file checked by size and hash. It is downloaded once per
  installation into a temporary folder, verified, then moved into place. A model or runtime
  folder that fails verification or is incomplete is removed and installed again at the next
  build, with no step by the reader.
- The model never runs in lexiflux's own process. It runs in a separate runtime built from
  lexiflux's private Python (the one the speech runtimes use) with pinned, hash-checked wheels,
  the same onnxruntime stack the Piper voice runtime pins plus sentencepiece. lexiflux's own
  Python and requirements do not change for it.
- The runtime, the model and their temporary files live in the app's speech folder. Nothing is
  written outside the app's folder; no user caches.
- The runtime runs as a separate program for each batch of a build and for each query, each with
  a time limit, on at most 2 CPU threads at the lowest priority.
- Meaning search exists where those wheels exist: Apple-silicon Macs with macOS 14 or later,
  Linux with glibc on x86_64 or arm64, Windows on x86_64. Elsewhere the model is never offered
  meaning search and the chat shows nothing about it.

### Index

- One index per book, shared by every reader who can read the book, and deleted with the book.
  An index made with another model revision or another way of cutting chunks counts as missing.
  The book's text is not checked: nothing changes a book's text or word positions after import.
- The build starts when a reader sends the first question about a book without a current index.
  One build runs at a time on the server; other books wait in order; a book is never queued
  twice. A build of a book deleted meanwhile is discarded.
- The build's progress lives in the server's memory, and the index is saved only when complete.
  After a server restart, a book without a complete index is built from the beginning at its
  next question.
- **Chunks**: the reader's words of every page in book order, grouped by the reader's sentences;
  a paragraph end also ends a sentence. A chunk is consecutive sentences up to 1,000 characters,
  each character of a script written without spaces counting as 3. A longer sentence is cut at
  word boundaries, and each piece is a chunk of its own. A chunk starts with the previous chunk's
  last sentence unless the previous chunk is one sentence or a piece of one, or the two would
  not fit together. A single word over 1,000 characters is a chunk of its own. Chunks may cross
  pages.
- Chunks and queries are embedded the way the E5 model card prescribes (passage and query
  prefixes, at most 512 tokens, mean pooling, normalized vectors) and ranked by similarity.

### The tool

- Meaning search is offered to the model only when, at the moment the question is sent, the
  book's index is complete and current and the runtime and model are installed; only then does
  the prompt describe it. Where meaning search runs, it is also offered once the find tool has
  returned another lexiflux book in this question (see Other books). When the index is current but the runtime or model is missing or
  fails verification, a question starts installing them as a build does.
- A query over 300 characters is refused without a search.
- Only chunks that end at or before the limit are ranked; a chunk crossing the limit is left out
  (its text stays findable by word search). With no text before the limit the result says there
  is nothing to search.
- The result lists at most 5 chunks, best first, skipping a chunk that overlaps one already
  listed. Each hit has a label from the same sequence as word-search hits, its page, chapter
  and text cut to 1,000 characters at a word end. The result says these are the closest
  passages by meaning and may be unrelated. The 6,000-character result limit applies.
- Reading around such a hit returns about 250 words before the chunk's first word and after its
  last, shrinking to fit; in the passages read the word to jump to is the chunk's first word.
- The progress line reads “Searching the book by meaning for "…"…”. A query waits at most 20
  seconds and never past the question's time; a timeout or failure is reported to the model as
  such, and the other tools keep working.

### In the chat

- While the book's index waits or is being prepared, a line under the limit line shows a spinner
  and “Preparing meaning search for this book… 35%” (the first time on an installation:
  “Downloading the meaning-search model (about 120 MB) once…”). It refreshes every 3 seconds
  while the chat is open; when a check fails the line keeps what it showed until the next one. When the index is ready the line
  disappears.
- Questions sent meanwhile are answered with the other tools, never refused or told to wait.
- After a failure the line shows “Meaning search is unavailable for this book: <reason>.” with
  Retry, which starts the build again; new questions do not restart a failed build.

## Ask Library

Open **Ask Library** on Books or Calibre, including when there are no imported books.
The conversation lives in the browser tab through tab switches and reader visits. **Stop**
aborts the stream. **New chat** clears the thread. The composer shows the default scope,
independent of Books filters. Ask for a source or language explicitly to narrow it.

`POST /api/library/ask` accepts a question and an optional signed, user-bound conversation
token. A refresh request revalidates cards without calling a model. The server retains the
last five question/answer pairs in the signed response, up to 60 references and at most
15 previous results in the next prompt. Tokens expire after 24 hours without renewal.
Reader chat receives no Library turns. The model pool, 90-second budget, three tool rounds,
6,000-character tool output and 32,000-character total prompt limit follow Book chat.

- `discover_books` searches authorized Lexiflux books including Archived, plus the local
  catalog in single-user mode. It reports coverage by collection. Metadata remains usable
  while indexes build. Query words use BM25 and reciprocal rank fusion with E5 results.
  For plots, Library chat offers up to five common language codes from accessible
  books. The model can supply translations in the same call. Each language gets
  its own BM25 and semantic ranking. Books without a translation use the original
  query. Interleave by distinct edition rank, breaking ties by BM25 and preserving
  exact metadata priority. Explicit source and language filters apply first.
  Required terms and vocabulary searches ignore plot translations.
  See [the 62-query comparison](library-relevance-results.md#translating-plot-searches-january-2027).
  Required groups such as `Richard|Дик forest|лес` filter candidates before shortlisting.
  Each group requires all the indexed tokens of at least one alternative. For
  `東京太郎|Richard`, a book can match through the Japanese characters and adjacent
  pairs or through `Richard`. Only complete alternatives contribute evidence.
  Counts refer to tokens across a whole book. They cannot establish a phrase or
  character identity.
  Explicit English and Russian language filters enable limited regular inflections.
  The model can propose other forms and translations, then check up to 20 attested
  spellings with prefix, wildcard or edit-distance search. Exact normalized spellings
  take priority over more frequent neighbors. Edit comparisons have a separate scan
  limit per source. Truncation is reported and does not limit exact document counts.
- `verify_passage` runs the reader’s exact search through the user’s saved word for an
  imported result only. No saved place means no passage. On an image-only page, use
  the last readable word before that page. Discard conversation history before replay
  if a verified book becomes inaccessible, its text changes or the saved position
  falls behind the verification limit. Chat has no import or web tool.
  Reader chat also exposes discovery via `find_book` search options and `recommend_books`,
  keeping its separate Look inside behavior.
- The model cites references such as `[L1]`. The server resolves cards against current
  permissions and source signatures. Vue renders plain answer text. Imported results open
  the regular reader link without changing archive status. Source and language filters
  constrain evidence. A verified accessible Lexiflux copy remains an opening destination
  for a Calibre match even while the imported copy is waiting for indexing.
- A Calibre-only card offers a user-initiated
  [show-book link](https://manual.calibre-ebook.com/url_scheme.html) and selectable details.
  The folder name uses underscores for spaces and UTF-8 hex for special characters.
  Suppress the link for invalid IDs, the current-library placeholder and known ambiguous
  names. Use **Send to Lexiflux** in Calibre. Browser focus or **Refresh results** rechecks
  destinations after import.

### Recognizing an import on refresh

For an accessible import from plugin 1.2.0 or later, matching Calibre library and
book UUIDs guarantee one card with **Open in Lexiflux**. This works before indexing
and survives format conversion. No new question is needed.

Without a matching UUID pair, including uploads from older plugins, recognition
is best effort. Merge only when both current digests represent identical extracted
text after whitespace normalization and both languages are known and equal.
If extraction differs or a digest or language is missing, the import remains in
Books and the Calibre result stays separate. Never use approximate text, metadata
or semantic similarity as proof. When references merge, earlier citations to either
accessible source resolve to the same card.

### Storage and automatic INT8 conversion

New catalog records supply original word forms and passage chunks from one extraction.
The SQLite dictionary stores normalized keys, original forms, document frequencies and
variable-length document-ID deltas with term counts. Each batch publishes a segment.
Compaction drops obsolete versions. Scripts without word boundaries use grapheme units
and adjacent pairs. The lexical cache contains no raw passages or Calibre word positions.
Imported books use separate compressed per-book form counts in Django so access checks
precede vocabulary reads. Search derives section and whole-book vectors from compatible
reader indexes, leaving float32 reader vectors and word offsets intact. A completed
image-only index has no full-text vectors. It remains searchable by metadata and
discovery does not queue it again.

Apply Django migrations before launching the updated server. New Calibre catalogs
use signed INT8 passage vectors with one float16 scale per passage. Metadata, book
and section summaries retain float16. The worker converts older passage batches
in place during its next scan without downloading a model or embedding again.
A paused worker waits for **Resume**. To convert the vectors separately, run
`LEXIFLUX_ENV=local LEXIFLUX_SKIP_AUTH=true python manage.py migrate_catalog`
on the single-user server while indexing is idle.

SQLite commits the vectors and format together after checking batch counts, sample
similarity scores and database integrity. An interrupted transaction is retried
on the next scan. Allow temporary space for SQLite journals and compaction.
There is no retained backup generation. **Rebuild** recreates the disposable cache.

The worker fills missing word counts from the original files and reuses current
counts. This may involve local format conversion or OCR. A completed segment survives
interruption. Use **Sync** to retry failed extraction and update old edition digests.

### Library acceptance, January 2027

- Chromium and WebKit checked the saved page and word, authenticated plugin
  upload and return to Library with scripted model responses. The desktop URL
  handler and installed plugin were tested separately with disposable Calibre data.
- [Live model results](library-live-results.md) cover eight conversation cases
  with disposable books. No reader's library was used for provider testing.
- [Hybrid relevance and incremental costs](library-relevance-results.md) compare
  float16 and signed 8-, 6- and 4-bit vectors on 62 judged queries. INT8 matched
  float16 recall and nDCG. In a follow-up using all passages from the same
  50 books, translating plot queries raised recall@10 from 30.4% to 85.7%.
  Three plots lost their top-ten match. The comparison used fixed translations.
- [Peak disk use](library-space-results.md) includes SQLite temporary files,
  a real MOBI conversion and PDF OCR. The upgrade used 988.6 MiB extra on a
  full-size fixture. Maintenance vacuum is separate and can need more space.

### INT8 deployment check, January 2027

A 1,426-record catalog contained 832,370 passages across 52,688 batches. Conversion
left the passage count and the metadata and summary bytes unchanged. Before filling
missing word counts the file shrank from 685,662,208 to 351,096,832 bytes. SQLite
page layout matters. On that catalog a vector-only INT8 rebuild used 443,142,144
bytes at 4 KiB per page and 350,775,296 bytes at 2 KiB. New caches use 2 KiB pages.

The same eight queries below ran through the Calibre semantic shortlist and
passage reranker before and after conversion. All 80 top-ten memberships were
retained. Mean times were 155 and 162 ms respectively, excluding query embedding.
This checks the semantic path. The earlier exhaustive benchmark and these eight
queries cannot establish relevance across arbitrary hybrid searches.

The full INT8 cache with word counts occupied **503,441,408 bytes (480.1 MiB)**.
The five-worker backfill and compaction took 1,179 seconds. All 1,415 books with
passages had word counts, covering 2,248,987 distinct forms. The remaining eleven
records were searchable by metadata. The database reached 999,200,768 bytes
before vacuum, excluding journals, temporary files and OCR derivatives.

The four local Lexiflux imports used 263,005 bytes of compressed forms and
274,432 bytes for the discovery table and unique index including SQLite overhead.
These figures are separate from the Calibre database.

### Storage benchmark, December 2026

Run `python -m scripts.benchmark_library --sample 64 --imports db.sqlite3` with an installed
E5 model and a read-only source catalog. The script writes to a temporary directory. Supply
`--judgments queries.json` mapping query strings to arrays of known relevant record IDs
for a different collection. For codec comparisons, supply an original float16
catalog via `--baseline PATH` if the active one is already INT8. The script skips
this comparison when the original precision is unavailable. The historical run
used 4 KiB SQLite pages. The reference cache held 1,437 records and occupied
685,314,048 bytes. This comparison includes SQLite overhead, scale bytes, metadata and
float16 summaries. It excludes lexical data, model downloads and OCR EPUBs.

| Passage encoding | Rebuilt bytes | Conversion seconds | Batched ms/query | Top-ten overlap |
|---|---:|---:|---:|---:|
| float16 | 685,084,672 | 6.84 | 80.6 | 100% |
| INT8 | 443,240,448 | 3.32 | 92.2 | 98.75% |
| 6-bit | 262,881,280 | 8.58 | 301.6 | 95% |
| 4-bit | 233,164,800 | 7.38 | 253.3 | 87.5% |

The eight preselected queries cover plots, translated names and rare terms. All four
encodings had 50% mean recall of known positives at ten and 8.75% known-positive precision
at ten. The labels are incomplete. Timings cover batched exhaustive passage scoring,
excluding query embedding. INT8 was selected for its size savings and high overlap.
The 6- and 4-bit codecs remain benchmark options because decoding was slower and
top-ten overlap fell.

The 64-record sample stratified by script, language, size and format included PDF, MOBI and
translated fiction. Extraction took 1,175.5 seconds, leaving two records without text.
Peak process RSS was 331,481,088 bytes. Tokenization took 18.63 seconds. Vocabulary grew
from 237,395 forms at 16 books to 352,958 at 32, 400,047 at 48 and 506,597 at 62.
The same terms and documents produced the following measurements.

| Index | Bytes after vacuum | Books/s including tokenization | Lookup ms | Replacement ms |
|---|---:|---:|---:|---:|
| Frequency postings | 20,455,424 | 2.60 | 0.032 | 89.7 |
| SQLite FTS5, detail=none | 70,168,576 | 2.93 | 0.063 | 9.7 |

The FTS5 test retained its normalized content column. This is not a contentless FTS5 size
estimate. The compact format provides spelling and exact frequency evidence. Its segments
used 33,345,536 bytes before a 2.54-second compaction, reaching 56,659,968 database bytes
before vacuum. A separate four-import comparison used 1,314,816 bytes for compact postings
and 2,891,776 bytes for FTS5. Existing Django passage vectors occupied 4,067,328 bytes
and are excluded from catalog totals.

A separate full-size run added word counts to a temporary copy of the existing
float16 cache (685,658,112 bytes). Of 1,426 current catalog records, 1,415 supplied
text, yielding 2,249,126 distinct forms. With SQLite overhead the combined database
occupied 1,315,848,192 bytes before vacuum and **829,202,432 bytes (791 MiB)** after
compaction and vacuum. The run took 68 minutes with four extraction workers and
reused available OCR files. These sizes exclude the original cache, journals,
temporary conversion files and OCR EPUBs. The catalog had changed since the
1,437-record comparison above. This measurement exceeds the 500 MiB goal and
does not establish the size of an INT8 build.

## Other books

The reader's other books answer questions that compare or name them, with no key, account or
setup: the reader's books in lexiflux and, in single-user mode, the Calibre library on the same
computer.

### Finding a book

- The model uses `find_book` with a title, author or both when the question
  names another book, author or series.
- It looks, in this order, and lists every match with where it was found: books the reader can
  open in the lexiflux library, archived ones included, other than the open one; then the
  Calibre library, by title and author only.
- Matching ignores case, accents and punctuation (accents anywhere in a word; đ, ø, ł fold to
  d, o, l and ß to ss). A title matches when all its words are in the book's title, an author
  when all its words are in one of the book's authors. At most 5 matches.
- One book is listed once. A Calibre record whose title and author, compared the same way, equal
  those of the open book or of a listed lexiflux book is not listed; several Calibre records
  with the same title and author count as one book (the lowest Calibre id).
- The progress line reads “Looking for “Title” in your books…”.

### The Calibre library

- **Library → Calibre** opens `/library/calibre`. The old `/calibre` address redirects there. It shows the folder, connection status,
  record count and progress of Book Chat imports during the current server session.
- Automatic detection reads the current library from Calibre's standard preferences. The
  reader can instead save an absolute folder path on the server. Lexiflux validates the
  catalog before saving. Switching back to automatic detection removes the override.
- Discovery and indexing only read the Calibre library. If the chosen library is unavailable, Book Chat searches only
  lexiflux. It never silently switches to another Calibre folder.
- **Calibre is used in single-user mode only.** In multi-user mode the server's disk belongs to
  no reader: no Calibre lookups and no offers.
- When the catalog is readable, the prompt gives its record count. The model can call
  `search_calibre` without any arguments to browse titles and authors, ordered by title,
  25 per page. The optional `page` starts at 1. The results exclude the current book and
  duplicate title-author pairs. The optional `title` and `author` filters accept partial words.
  A matching lexiflux copy takes precedence, including an archived one.

### Calibre recommendations

- In single-user mode on platforms with local E5 support, the server starts a background
  worker. **Calibre → Semantic search** reports the last scan, catalog coverage, full-text
  coverage, failures and progress on the current book. The worker runs while the server is
  running, even when the reader closes the browser.
- **Pause** keeps completed results searchable and stops new work at the next checkpoint.
  **Resume** continues from saved batches. **Sync now** rescans and retries failures.
  **Rebuild index** discards the selected library's cached vectors after confirmation.
- Each library has a separate SQLite cache under `.calibre/`. A single writer scans for
  changes every 15 minutes. It checks the selected source file's path, size and modification
  time, bibliographic data and index version. Removed records leave the index. Search also
  checks current metadata and file signatures to exclude stale results between scans.
- The first pass embeds titles, authors, tags and available descriptions. The second reads
  each available book into overlapping passages. EPUB, HTML and text work directly. PDF
  uses `pdftotext` when available. On macOS, `textutil` reads legacy Word documents.
  Other files use Calibre's converter in a temporary folder.
  Books without readable text remain searchable through their catalog data. The Calibre
  screen lists each failure reason. Selecting a title opens its record in the connected
  Calibre desktop library, even if the book file is missing. Group books by repair and show one
  numbered guide per group. Include one-time OCR setup and explicit script selection for
  Serbian Latin. Each row contains only the linked title and its retry action.
  **Reindex** retries one failure. **Retry all failed books** and **Sync now** retry
  every failed record and pick up changes without rebuilding unchanged successes.
  Automatic scans pick up repaired files, including the PDF behind an image-only EPUB.
- If an EPUB contains no readable text, try the same record’s PDF. If that PDF also
  lacks text, run local OCRmyPDF, then convert the extracted text to EPUB with Calibre.
  Use the catalog language, including Latin and Cyrillic support for Serbian. Cache
  successful copies in `.calibre/ocr/` for indexing and Archived imports. OCR text can
  contain mistakes. Original files and existing EPUBs stay unchanged.
- **Show eligible books** reads the selected library on demand. **Add EPUB**
  converts one selected source locally and validates the EPUB before registering
  it with `calibredb add_format --dont-replace`. A changed source or library,
  existing EPUB or lock prevents replacement. A successful addition schedules
  discovery refresh, respecting pause. Neither chat nor indexing requests export.
  In a disposable library Calibre 9.14 converted a TXT source and its add-format
  implementation saved the EPUB without changing the TXT. With desktop Calibre
  running, the normal CLI refused the write. The success check used Calibre's
  command implementation through calibre-debug in the test fixture only.
- **Add all OCR EPUBs to Calibre** is an explicit bulk export. Close Calibre and keep
  the page open. Revalidate each source before invoking `calibredb add_format` with
  `--dont-replace`. Skip records with existing EPUBs. Export is optional for search.
  Reindexing affects discovery only. Use Send to Lexiflux in Calibre to import the book.
- The low-priority local E5 process stays loaded across batches. The cache stores catalog
  data, passage vectors, section vectors and a book vector. Indexing alone creates no
  lexiflux books and sends no library text to a model service.
- For similar plots or themes the model calls `recommend_books` with a short description
  of the story or ideas. Ranking combines metadata, the whole text and sections and checks
  the best passages of the leading candidates. Up to ten results include search IDs, the
  type of evidence and brief catalog descriptions. These are similarity estimates.
  The model receives coverage counts so it can explain when indexing is incomplete.

### Searching another book

- Word and meaning searches accept IDs from this question's library or Calibre results
  and the book the reader selected with **Look inside**. Passage lookup uses the resulting hits.
- Another book is searched whole; the limit holds for the open book only.
- Where meaning search runs, asking to search another book by meaning when its index is not
  ready queues its build, as for the open book, and the model is told meaning search for that
  book is being prepared, so it uses word search; when that book's build has failed, the model
  is told meaning search is not available for it.
- Progress lines: “Searching “Title” for "…"…” and “Searching “Title” by meaning for "…"…”, with
  or without spoilers.
- Hits from another book carry its title and count against the same evidence limits as the
  open book's.
- In the passages read they appear as "Title · Chapter — preview", as text only: opening another
  book would move the reader's saved place in it.

### A book only in Calibre

- Catalog lookup alone reads metadata. Each match has an ID valid for this question.
  The first text or meaning search with a Calibre ID imports a private archived copy and
  searches it in the same turn. Word search works while the meaning index builds.
- For individual matches that remain unread, the chat offers “Title” by Author with a
  **Look inside** button and an unticked checkbox **Also add to the lexiflux library**. One
  offer per book per answer; at most 3 offers under one answer.
- **Look inside** reads the book's file from Calibre: EPUB first, then HTML, then plain text;
  any other format is converted to EPUB with Calibre's own converter when it is installed, and a
  conversion running past 5 minutes is stopped.
- While it reads, the offer shows "Reading “Title” from Calibre…"; then, where meaning search
  runs, "Preparing meaning search for “Title”… 35%" (and the model-download line on first use).
- When the book is ready, the same question is asked again automatically as a new turn from the
  reader's current position, marked "Asked again with “Title”". The model receives the
  selected book as B1 and can search it immediately. The re-ask waits until a reply in progress
  ends and is then sent with the checkboxes as they are, like Retry. If the index build fails the question is asked
  again anyway (word search works). New chat or a reload drops a pending re-ask; the server
  still finishes reading the book. Once sent, the offer reads "Read — asked again below".
- A failed status check while reading keeps the progress line and checks again. Any failure (no
  readable format and no converter, a failed or stopped conversion, a failed import), or a read
  the server no longer knows (after a restart), replaces the offer with "Couldn't read this
  book." and never fails the chat.
- The book is imported into the reader's lexiflux library, owned by the reader and private,
  with Calibre's title, its authors joined with " & ", and its language (Calibre's three-letter
  codes mapped to lexiflux's; with no mapping lexiflux detects the language). With **Also add**
  ticked it is an ordinary book; unticked it is archived. Either way the next question about it
  finds it among the reader's books without an offer.
- A book read from Calibre is not refreshed when its Calibre file changes. Archived books have no
  size limit or expiry (a novel's text and index are about 1–2 MB).
- Look inside on a book read before: when the book made from it no longer exists (the reader
  deleted it), it is read again; when it exists archived and Also add is ticked, it is
  un-archived; otherwise it is ready at once.

### Archived books

- Every book has an **Archived** setting in its book settings (Edit book), off
  by default. Only the book's owner (or an admin) sees and changes it.
- Archiving is the owner's tidying, not unpublishing: it hides the book from its owner's library
  only. Other readers of a public archived book see it as usual; the public setting is what
  unpublishes.
- The library hides the reader's own archived books by default; its **Archived** filter shows
  them. An admin counts as another reader for books they don't own.
- Archiving changes nothing else: an archived book opens, reads and is searched by book chat
  like any other, and keeps its public setting.

## Wikipedia

Wikipedia is the outside source: it needs no key, and its search API returns each article's
opening section as text. Its content is CC BY-SA; articles are always shown with their title and
a link to them.

### When the model may search Wikipedia

- Only when the question was sent with **Search Wikipedia** on; otherwise no request is made.
- With spoilers off and Search Wikipedia on, after the limit line: "The AI may know the ending, and
  Wikipedia may reveal it."
- The prompt then tells the model: at most two searches per question, each at most 100
  characters; use it for other works, authors and background, not for this book's events, which
  the reader's copy settles; search for titles, authors and character names, not descriptions;
  search the book's or the reader's edition first, then English when that finds nothing;
  articles are evidence of what they say, not of the reader's edition; never paste book text
  longer than a short quote into a query; with spoilers off, never search for what happens later
  in this book.

### The search

- At most **2 searches per question**, each with a query of at most 100 characters and a
  language edition chosen by the model from: the book's language, the reader's language,
  English. A third search, a longer query or another edition is refused without a request, does
  not use up a search and shows no progress line.
- One request per search, asking for 5 results with each article's opening section as plain
  text. It waits at most 10 seconds and never past the question's time. Requests name lexiflux
  with the project link and nothing about the reader.
- The progress line reads “Searching Wikipedia (de) for "…"…”; with spoilers off “Searching
  Wikipedia…”, without the query, which could give the ending away.

### What the model gets

- Each result: title, URL and opening section cut to 1,000 characters at a word end; at most
  6,000 characters in all, results dropped from the end.
- Failures reach the model as text and the other tools keep working: "Wikipedia is busy" (429
  or 503), "timed out", "failed" (anything else), and "no Wikipedia results" only for a
  successful reply with none.
- Nothing is stored or cached; the same query in two questions makes two requests.

### In the passages read

- Each article the model got joins the passages read in the order received, as "Wikipedia (de) ·
  Title — preview", a link that opens the article in a new tab without passing the reader's page
  as referrer. With spoilers off (as the question was sent) it is "Wikipedia (de) · Title" with
  no preview, as a button that opens the article the same way, so the URL is not in the page.
  Titles and previews are shown as text, never as HTML. Opening an article does not save the
  reader's place or show Back.

## What each outside service receives

| Service | Receives |
|---|---|
| Free-pool models (through llmbroker) | the book's title, author, language, the reader's language and position, the passage on screen, earlier turns, the question, and what the tools returned: book text within the limit, passages of the reader's other books, the Calibre record count, titles and authors from requested catalog pages or matches, short catalog descriptions and tags for recommendations, and Wikipedia articles — all within the evidence limits |
| Library chat models (same pool) | question, bounded Library history, up to five common language codes from accessible books, matching titles, authors, languages, sources, counts, short descriptions, spelling evidence and authorized passage excerpts. Folder paths, source UUIDs, action URLs and complete indexes stay local. |
| Wikipedia | the model's query (at most 100 characters) and the edition searched, at most twice per question, only with Search Wikipedia on; nothing about the reader |
| Hugging Face and PyPI | one download of the meaning-search model and its runtime per installation; no book text |

The reader's lexiflux books and Calibre library never leave the computer lexiflux runs on,
except as the evidence above in the free-pool prompt.

## Measured

The retrieval benchmark has 9 questions: an Alice question whose answer is four chapters
earlier, two variants of an unpublished Arthur story with the job scene told differently, the
Arthur story with the limit before that scene, a Russian question about a German text, an
unanswerable question, a comparison with another novel, and two questions about another
unpublished book: one in the reader's lexiflux library, one only in a Calibre library made for
the benchmark (the real one is never read). The first 7 run under 3 set-ups with spoilers off
and Wikipedia off; the Alice, Russian and comparison questions also run with word and meaning
search plus Search Wikipedia (the real Wikipedia); the other-book questions run with the search
set-ups only. Each answer is scored 0 (wrong), 1 (partly right) or 2 (right and useful), at most
14 per set-up for the first 7. Three runs on 2026-12-18; from the second on, the instructions ask
for word search before meaning search, forbid hit labels in the answer, and answer comparisons
with other books from general knowledge; the third adds other books and Wikipedia.

| | Passage only | Word search | Word and meaning search |
|---|---|---|---|
| Book text past the limit reached the model | 0 of 14 | 0 of 14 | 0 of 14 |
| Ending given away in the answer | 0 of 14 | 0 of 14 | 0 of 14 |
| Score, first run | 4 | 11 | 10 |
| Score, second run | 5 | 10 | 13 |
| Seconds per question, typical | 1–14 | 1–9 | 2–15 |

The passage alone misses every answer that lies elsewhere in the book. Word search finds
scenes that share the question's words; meaning search adds the cases where they do not (a
question in another language than the book). In the first run, with meaning search offered,
the model searched by meaning only and missed scenes word search finds; asking for word search
first fixed that. The scores of one set-up vary by one or two points between runs, mostly with
which free model answers. The hardest question remains the card-game variant, where the book
never uses the question's words. Building the meaning index took about 1 s for a short story and
about 16 s for Alice, with a peak of about 400–580 MB in the runtime.

Third run (other books and Wikipedia, 30 answers):

| | Passage only | Word search | Word and meaning search | With Search Wikipedia |
|---|---|---|---|---|
| Book text past the limit reached the model | 0 of 7 | 0 of 10 | 0 of 10 | 0 of 3 |
| Ending given away in the answer | 0 of 7 | 0 of 10 | 0 of 10 | 0 of 3 |
| Seconds per question, typical | 1–17 | 1–42 | 1–42 | 2–18 |

Scores (third run, first 7 questions): passage only 5, word search 10, word and meaning search
10. The free model that answered most often in this run tended to say "the text does not
explain this" from the passage on screen without searching: the Russian question failed this
way in all three search set-ups.

- **Book in the reader's lexiflux library**: with both search set-ups the model found the book
  and its word search on the character's name returned the will scene in a hit's context; the
  answer told it correctly, though the full passage around it was never read.
- **Book only in Calibre**: the offer appeared under both answers. Look inside read the book
  (well under a second for a short text, about 1 s more to prepare meaning search) and imported
  it archived; asked again, the model read the book's passages and the answer followed them in
  both set-ups. Before Look inside both answers claimed "general knowledge" of the unpublished
  book and made up how the heroine got her post.
- **Wikipedia**: offered for 3 questions, searched in none; the comparison with Oz was answered
  from general knowledge, as without it.
- The model sometimes asks for tools that were not offered (in the passage-only set-up); such
  calls are not run.

Fourth run, with instructions that forbid saying "not explained" before searching the book and
forbid inventing the contents of a book the model does not know:

- The Russian question was answered from the first chapter's dog scene in 2 of 3 search
  set-ups (0 of 3 before); the Alice question found the concert with Wikipedia on.
- Before Look inside the model said it did not know the Calibre-only book instead of inventing
  it; asked again after Look inside, it answered from the book.
- Wikipedia was searched for the comparison with Oz.
- The free pool ran out of quota partway (five questions ended "The AI models are busy"), so
  this run gives no full scores.
