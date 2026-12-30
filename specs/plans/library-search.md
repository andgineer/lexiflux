# Library chat and hybrid book search

Proposed implementation plan. Extend [Book chat](../book-chat.md) with a Library
conversation that works before the reader opens any book. A single question
searches accessible Lexiflux books, including Archived, and the connected Calibre
library. Discovery is read-only. The reader chooses what to open or import.

## 1. Put Calibre and chat in Library

Move Calibre from the root menu into Library. Connecting a collection, checking
its coverage and finding a book belong together. Keep the progress display and
controls visible on a dedicated tab, with a compact progress or error indicator
on its label so indexing stays discoverable.

- In `LibraryView.vue`, provide **Books** and **Calibre** tabs above the existing
  book filters. Keep All, Archived and language filters inside Books. Preserve
  the current search field, reading position links and offline saved books.
- Keep `/` and `/library` opening Books. Mount the existing `CalibreView` at
  `/library/calibre`, redirect `/calibre` there and remove the separate
  `TopBar.vue` menu entry. Update setup links, route guards and offline routing.
  Preserve the clickable titles in the metadata-only error list. Reuse the same
  Calibre record links for chat results. Retain folder selection, auto-detection, sync, pause, resume, rebuild and errors.
- Show Calibre even before setup in online single-user mode. Omit the tab and
  block Calibre APIs and tools in multi-user mode. Keep Books usable offline.
- Place **Ask Library** in the shared Library header, including on an empty
  Books tab. Open a side panel on wide screens and a full-screen conversation
  on phones. Keep the conversation across tab changes, with Stop and New chat.
  Show the actual search scope near the composer. Tab selection and local list
  filters never silently restrict it. Allow explicit source or language requests.
  Explain offline, missing model and disconnected catalog states separately.

## 2. Deliver one conversation and two destinations

Start with existing metadata and vector search so navigation and plugin handoff
can ship independently of index changes.

1. Add a Library chat endpoint and Vue client using the existing model selection,
   streaming, cancellation and tool budgets. Use a separate prompt and per-user
   conversation scope without a current book, reader position or dummy book ID.
   Never include this history in a reader conversation by default.
2. Provide a single discovery tool that queries both sources by default, even
   when one already has good matches. Include Lexiflux-only uploads. Use the
   Library queryset for access checks and the existing Calibre availability
   check on every call. Return per-source coverage, partial failures and stable
   references scoped to the conversation. Revalidate references on follow-up.
3. Have the model cite result IDs. The server resolves these into structured cards
   with title, authors, language, source badges, match evidence and allowed
   actions. Render links in Vue. Never use model-generated URLs or file paths.
   A follow-up like “Which of those do I already have in Russian?” can reuse IDs.
4. Prefer **Open in Lexiflux** for imported books, including Archived. Reuse
   `readerUrl(book)` and normal resume behavior. Opening an archived result must
   preserve its status. For a verified duplicate show one card with both badges.
5. For Calibre-only results offer **Show in Calibre** and a short instruction to
   select **Send to Lexiflux** in the desktop toolbar. Use Calibre's documented
   [show-book URL](https://manual.calibre-ebook.com/url_scheme.html)
   `calibre://show-book/Library_Name/book_id` to select the record in the main
   window. Use the connected library's Calibre name, encode special characters
   per the manual and validate the numeric ID. Never assume the currently open
   library. Only launch on a user click. Give a copyable library name, title,
   author and ID for remote browsers, missing URL handlers or ambiguous names.
   Suppress unsafe links when the target cannot be identified.
6. Keep the plugin's existing conversion, confirmation and import workflow.
   Add optional source library and book UUIDs to the plugin request and retain
   provenance on successful imports, including reader chat's Archived imports.
   Support older plugins. Refresh results on return to Library and offer a manual
   refresh. Match by verified provenance or identical edition content. Keep
   uncertain matches and different translations separate. Never merge by title alone.

Library chat must never trigger the reader chat's automatic Archived import.
Use a discovery-only tool set. Permit passage verification for authorized imported
books under existing reading and spoiler limits. For Calibre-only books explain
when a quote requires import. Keep reader chat's existing Look inside behavior.
Send the model only bounded result evidence under existing provider privacy rules.

## 3. Benchmark before choosing storage

Use a reproducible read-only sample stratified by language, script, length and
format. Include PDF, MOBI, translated fiction and books without extractable text.
Write benchmark data outside the active index. Record extraction time, peak memory,
indexing throughput, query latency, file sizes and temporary migration space.

| Component for 1,437 Calibre records | Planning estimate |
| --- | ---: |
| Current float16 catalog | 650 MiB measured |
| INT8 passage vectors with float16 metadata and summaries | ~330 MiB |
| Original forms, dictionary, compressed posting lists and statistics | ~120–320 MiB |
| Combined Calibre index | ~450–650 MiB |

Aim for under 500 MiB if quality holds. Report the actual full build size including
SQLite overhead. Measure imported-only books separately. Exclude existing Django
book data, model downloads and any additional EPUB copies from the catalog figure.

- Compare float16 with signed 8-, 6- and 4-bit passage vectors, including scales
  and packing costs. Keep metadata, book and section vectors at float16. Start
  with INT8 as the candidate. The earlier 200-book test found 99.2% top-ten
  overlap for INT8. Repeat with natural-language queries, translated names,
  rare terms and judged plot matches. Measure recall, top-ten relevance and
  latency against the baseline. Ranking overlap alone cannot establish quality.
- Compare compact postings with SQLite FTS5 using the same corpus and queries.
  Measure vocabulary growth, incremental update cost and on-disk overhead.
  Keep float16 if smaller formats materially harm retrieval. Publish measurements
  and the chosen trade-off in the spec before enabling migration by default.

## 4. Share retrieval across collections

- Use a common search interface over separate Calibre and Lexiflux sources.
  Reuse the existing Calibre worker and Django book pages. Derive book and
  section summaries from existing imported passage vectors where compatible.
  Queue missing indexes in the background. Preserve `BookMeaningIndex` word
  positions and reader precision. Reuse matching content only when text,
  segmentation and model versions agree. Keep access checks ahead of ranking,
  vocabulary suggestions, document frequencies and counts.
- Tokenize extracted text once before overlapping embedding chunks. Count each
  occurrence once. Preserve original spellings and scripts alongside Unicode
  normalized lookup keys. Use language-aware segmentation for unspaced scripts.
  Store one vocabulary entry per distinct form, document lengths, document
  frequencies and compressed lists of sorted document ID deltas and term counts.
  Omit Calibre word positions and raw passages. Benchmark small immutable
  segments with periodic compaction for additions, replacements and deletions.
- Expose bounded vocabulary lookup by language, prefix, wildcard and edit
  distance. Return attested spellings and document counts. Expand queries with
  language-specific inflections when available. A lemmatizer alone cannot
  generate all forms. Use the model to suggest translated names, aliases and
  transliterations, then verify candidates against the vocabulary. Avoid a
  separate persistent lemma or character database initially.
- Score lexical matches with BM25. Support alternative spellings within a group
  and intersections across groups. Report which forms actually matched and how
  often. Distinguish book-level co-occurrence from a phrase or proof of identity.
  Never treat embedding similarity as evidence that a name occurs.
- Use semantic retrieval for plot and theme questions. For mixed requests apply
  required term filters before shortlisting and combine lexical and semantic
  rankings with reciprocal rank fusion. Deduplicate verified editions before
  limiting results. Retain exact passage search for imported books. Share these
  discovery tools with reader chat without bypassing its evidence limits.

## 5. Migrate and keep both indexes current

Version vector encoding, tokenizer, extraction and posting formats independently.
Use the current cache resolver and follow the [app home plan](app-home.md) when
available. Convert existing passage batches directly without reconversion or
re-embedding. Building the first lexical index requires one text extraction pass.
For new books feed both indexes from the same extraction.

Reuse the startup, periodic and manual Calibre scans. Track source changes,
deletions, folder switches and missing drives. Invalidate imported entries on
content change or deletion and recheck access immediately. Keep metadata results
available during builds. Report coverage and failures separately for lexical and
semantic search. Resume after interruption, verify counts and sample searches,
then atomically activate the new generation. Preserve rollback until verified.

Keep Calibre read-only by default. Treat saving converted EPUBs as a separate
optional feature after discovery ships. If enabled explicitly, validate the EPUB,
register it through `calibredb add_format --dont-replace` against the selected
library and record, preserve originals and handle library locks. Reconcile the
new preferred source once without a conversion loop. Never write directly to
Calibre's database or add a format as a side effect of a chat question.

## 6. Verify before rollout

- **Django tests** cover mixed sources, archived and private books, missing
  indexes, stale IDs, plugin provenance, duplicate titles, permissions, changed
  files, interrupted migrations and rollback. Check that discovery creates no
  books and never writes to Calibre.
- **Search fixtures** include translations with unrelated character spellings,
  inflections, false friends and a control book with a similar plot but no named
  character. Verify exact counts, ranking, incomplete coverage and honest answers
  when the name cannot be resolved.
- **Vue and Playwright** cover tab visibility, old URLs, offline mode, mobile
  layout, follow-ups, streaming cancellation, validated links and plugin return.
  Check a real desktop handoff with a disposable library and the installed plugin.
- **End-to-end acceptance** starts with “Which books in my library have a plot
  like The Black Arrow?” Include a relevant imported-only title and a Calibre-only
  title. Open the first at its reading position. Select the second in Calibre,
  send it through the plugin, return and confirm one result opens in Lexiflux.
  Repeat without Calibre connected and with an empty Lexiflux library.
- Update `specs/book-chat.md`, Library help, plugin documentation and privacy
  disclosures alongside the corresponding implementation stages.
