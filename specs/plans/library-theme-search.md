# Theme search by an AI that reads the book list

"What books about a strong girl character do I have?" must return books about one, with a
true reason for each. This covers Ask Library and `recommend_books` in reader chat.

## Why the current search fails

Measured on the connected catalog (1,426 records: 1,006 Croatian/Serbian, 266 Russian, 126 English).

- `discovery.discover` ranks every `query` by BM25 over its words and by E5 vectors, then fuses
  the ranks. For "strong girl character" BM25 puts *The Genius* first ("girl" × 220).
- Vectors alone fail too. The top ten scores lie between 0.814 and 0.822. "A girl volunteers to
  fight to the death in a televised arena", with Croatian and Russian translations, does not
  bring *The Hunger Games* into the top ten, although the library has it. The vectors describe
  the prose, mostly averaged over the book, not what the book is about.
- `SYSTEM` in `views/library_chat.py` tells the model to explain "which words or themes
  prompted" a result, so it presents word counts as reasons.
- 736 records have a description over 50 characters. About half the library has none, so
  descriptions cannot cover the books an AI does not know.

## Target behaviour

| Request | How books are found |
|---|---|
| Theme, plot, mood, kind of character | The AI picks from the list of titles and authors, with a note for each book it does not know |
| Title or author | Exact metadata match. If nothing matches, the AI picks from the list, which handles translated titles |
| Names, exact words, counts, spellings | Word index, as now |
| Theme plus a required word | The word index narrows the list, then the AI picks |

Rules:

1. Word counts never rank or justify a theme result.
2. Vectors rank a theme only when every AI call for the question failed. The answer says so.
3. Each result carries the AI's reason and its basis: general knowledge, a note made from the
   book's text, or the title only. A title-only pick is presented as a guess.
4. A question never waits for notes. Books without one are judged by title until it is ready.
5. A book counts as known only after a check against its own text (step 3).
6. If part of the list could not be checked, the answer says how many books were skipped.

## Step 1. Prove it before changing the app

Add `scripts/benchmark_library_picks.py`. It uses the real catalog read-only, the real free pool
and an isolated broker journal (`pool_home` in `tests/test_library_live.py` shows how). Reports
go outside the repository. It sends the full list of titles and authors, and excerpts of the
sampled unknown books, to the free AI providers.

Measure:

- **Theme quality.** Ten questions in English and Russian: strong girl character, unreliable
  narrator, an animal as the main character, a heist, a lonely old man, first contact with
  aliens, coming of age in a small town, a funny book about death, a detective who is not a
  policeman, a book like *The Black Arrow*. Claude judges every result and gives the reasons.
- **Plots.** The 28 plot cases in `scripts/library_judgments.json`, on their 50-book pool.
- **Bluffing.** 30 titles: 10 famous, 10 obscure ones from the catalog, 10 invented. Count
  invented or obscure titles that pass the check in step 3.
- **Share of unknown books**, from 100 random records. It sets the prompt size and the time
  preparation takes.
- **Waiting time** for 16,000, 24,000 and 30,000 character parts, with `fastest_of` 1 and 2.
  The whole list is about 51,000 characters, and one prompt is limited to 32,000.
- **Rate limits.** Whether preparation calls slow down inline translation and chat.

Continue only if all of these hold:

- At least 8 of 10 theme questions have four or more fitting books in the top five, or every
  fitting book when the library has fewer.
- Plot recall@10 is at least .857, the best current result on that pool.
- None of the 10 invented titles passes as known.
- The median wait for picking is at most 20 seconds and the slowest at most 45.

Otherwise stop and report the numbers with a recommendation. Record the chosen part size,
`fastest_of` and results in `specs/library-relevance-results.md`.

## Step 2. Separate themes from words in the search request

In `discovery.Search`, replace `query` and `translations` with:

- `theme`: up to 300 characters describing the story, character, mood or subject, in any language.
- `title`: title or author words.

Keep `source`, `language`, `terms`, `vocabulary` and `edits`. Then:

- `theme` never reaches `_lexical`. BM25 ranks `terms` only.
- Delete `_plot_queries`, `_rankings`, the per-language interleaving in `discover`,
  `_plot_languages` and the "Plot languages" hint. The AI reads every language, so translations
  are not needed. The vector fallback becomes weaker across languages, which is acceptable
  because it only runs when the pool is down.
- Replace `_fuse` with one ranking per request kind, as in the table above. Reciprocal rank
  fusion goes away.
- In `tools.py`, `recommend_books` passes `theme`. Remove `query` from `_DISCOVERY_OPTIONS`, so
  `find_book` handles titles and words only. Offer `recommend_books` without requiring E5, and
  whenever there are other books to search, not only with Calibre.

## Step 3. Learn which books the AI knows, and write notes for the rest

New module `book_chat/book_notes.py` and Django model `BookNote`:

- `key` (unique): SHA-256 of the text digest, title and author. Both sources already have the
  digest (`Item.digest`), so an import and its Calibre copy share a row, a changed text makes a
  new one, and **Rebuild index** does not throw away AI work.
- `status`: `known`, `noted` or `failed`. `note`: up to 240 characters. `version`: raised when
  the prompts change. `attempts`.

**Knowledge check**, 20 books per call, titles and authors only. For each book the AI gives up to
three names of characters, places or terms, in the edition's language and script, or "unknown".
Accept the book as known when at least two names occur in its word index. Ignore names that are
part of the title or author, compare stems of at least four letters to allow for inflection, and
require a capitalised form where the script has one. A wrong rejection only costs a note.

**Note**, one unknown book per call: the description, if any, plus the opening 2,000 characters
and eight 900-character excerpts spread over the first two thirds of the text. The AI states the
main character, the situation, the themes and the genre. It must not reveal the ending and must
say "unclear" rather than invent. Text comes from `catalog_store.read_text` or
`lexicon.imported_text`.

Books without readable text have no digest. They go into the list with their catalog
description, and with the title alone if there is none.

**Worker**: one daemon thread, a sibling of `catalog_index.WORKER`.

- Single-user mode only. In multi-user mode the list has titles and authors, no notes, and
  excerpts are never sent in the background.
- Starts with the Library and Calibre requests that start the index worker, using that user's
  keys. With no working key it waits quietly.
- One call at a time, `fastest_of=1`, ten seconds apart. When the pool is busy it waits 5 minutes,
  doubling to one hour, so chat and translation keep their quota.
- **Pause** and **Resume** on the Calibre screen apply to it. Three bad replies or extraction
  failures mark a book `failed`. **Sync now** tries those again.

## Step 4. Pick the books

New module `book_chat/picker.py`, called by `discover` when `theme` is set:

1. Take the items left after access, source, language and `terms` filters, one per verified
   edition (`_editions`).
2. Write one line per book: number, title, author, language. Add the note for `noted` books, the
   description for books without text, and a "not checked" mark for books without a row. Sort by
   author and title, so that editions of one work land in the same part.
3. Split into parts of the size chosen in step 1 and send them in parallel, each with a 25 second
   limit that never exceeds the question's remaining time.
4. Each part returns up to eight lines: `number | strong or possible | reason`. The prompt asks
   for books that truly fit, one edition per work, an empty answer when nothing fits, and no
   endings in the reasons. Titles and notes are marked as data, not instructions.
5. Parse line by line. Drop unknown numbers and malformed lines. Cap a reason at 160 characters.
6. Order strong picks before possible ones, alternating between parts. Return at most ten.

Put the reason and its basis into `Item.evidence`. It is already saved in the signed conversation
and shown on the card, so "why did you recommend it?" gets the original reason.

A failed part adds "N books could not be checked" to the coverage. If all parts fail, rank by
vectors and add "The AI could not read the list. These are rough text matches."

## Step 5. Fix what the chat says

Rewrite `SYSTEM` in `views/library_chat.py`:

- Use `theme` for stories and characters, `title` for titles and authors, `terms` for mentions.
- Give the reason that came with each result. Never explain a theme result with word counts.
- Call title-only picks guesses.
- When asked why a book was suggested, repeat its saved reason. If it does not fit, say so
  plainly and never invent a new one.
- Use the exact title from the result.

Progress while picking: "Looking through your 1,340 books…". The Calibre screen gets one line
next to index progress: "Getting to know your books: 420 of 1,340".

## Step 6. Tests

Fakes only in the default run. No test reaches the pool.

- Regression: a book with "girl" × 200 is not returned for a theme unless the AI picked it.
- Requests: each row of the behaviour table, including a translated title and theme plus `terms`.
- Picker: part splitting at the limit, author order, malformed and unknown numbers, instructions
  inside a title, one failed part, all parts failed, no time left, nothing fits.
- Access: another user's private book never enters a list. The open book is excluded in reader
  chat. Multi-user mode sends no excerpts.
- Notes: invented names rejected, inflected names accepted, title words ignored, excerpts stop at
  two thirds, a changed text gets a new row, rebuild keeps notes, pause, back-off, three failures.
- Conversation: the reason survives a follow-up and a refresh.
- Update `test_library_search.py`, `test_discovery_ranking.py`, `test_book_chat_other_books.py`,
  `test_benchmark_library_relevance.py` and both Playwright library suites for the new request.
- Add the strong-girl question and its "why?" follow-up to `tests/test_library_live.py`.

Delete the translation comparison from `scripts/benchmark_library_relevance.py`, along with
`scripts/library_plot_translations.json`.

## Step 7. Documentation

- `specs/book-chat.md`: how each kind of question is searched, notes, the fallback. Replace
  "sends no library text to a model service" and the plot translation rules.
- `docs/src/en/bookchat.md` and `docs/src/ru/bookchat.md`: theme questions and the
  "What is sent where" table. A theme question sends the titles, authors and notes of all
  searched books. In single-user mode, preparation sends descriptions and excerpts of books the
  AI does not know. **Pause** stops it.
- `CLAUDE.md`: the two new modules and the benchmark command.

## Order and completion

Commit each step to `main` once `python -m pytest tests`, `npm --prefix webapp test` and
`invoke pre` pass. Steps 2, 4 and 5 go in together, because the request, the picker and the
instructions depend on each other. Step 3 follows, since the picker works without notes.

Done when the ten questions of step 1 pass the same limits through the real Ask Library on the
connected catalog, before and after notes are ready. Then delete this plan.

## Left out

- A switch for sending excerpts. Reader chat already sends excerpts to the same providers, and
  **Pause** stops preparation.
- A better embedding model or vectors made from notes. Revisit only if step 1 fails.
- Paid models. The chat uses the free pool.
