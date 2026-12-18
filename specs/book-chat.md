# Book chat

Book chat is the reader's conversation with an AI about the book they are reading
([#117](https://github.com/andgineer/lexiflux/issues/117)). The reader can ask about the
passage on screen, an earlier event anywhere in their copy, or a different book, and it works
even when the model has never seen the book.

The model gets the passage on screen with every question and decides itself whether to answer
directly or to search the book (and, when the reader allows it, the web). Nothing is searched
before the model's first call. All questions of one chat share one conversation.

| Reader asks | What happens |
|---|---|
| "Who does 'he' refer to here?" | Answered from the passage on screen. |
| "How did Arthur get this job?" | The model searches the earlier text, follows leads, and the answer lists the passages it read. |
| "Isn't this the same plot as …?" | Compared using what the reader has reached; web sources for works the model does not know, when Search the web is on. |
| "Does Arthur keep the job?" | With spoilers off, the answer says what is known so far and does not hint at a later reveal. |

## The limit

- **The limit is the last word wholly visible on screen.** Everything taken from the book —
  the passage on screen, search hits, passages read, chapter titles — stops at the limit.
  Nothing past it reaches the model or the reader.
- A word cut by the top or bottom edge of the text area, or hidden under the sidebar, is not
  visible. When no word is wholly visible (a picture fills the screen, an empty page), the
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
  instruction; the warning under Search the web says so.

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
meaning search is available, see below) and search the web (when allowed, see Web search).
Nothing the model sends can change the book, the reader or the limit.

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

- The reply streams: first the limit as the server checked it and whether spoilers and web
  search apply to this question, then a progress line for each tool call that runs (such as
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

### Tab and controls

- **Book chat** (chat-bubble icon) is a permanent tab, the first of the reader's sidebar. It is
  there with no selection, with no AI articles, and on phones once the sidebar is opened. It
  opens by default only when the reader has no AI articles; otherwise the first article opens.
  Selecting words while Book chat is open shows the translation popup and loads no article.
- Top to bottom the tab holds the turns (scrolling), the subject line, **Allow spoilers** with
  the limit line, **Search the web** with its warning, and the question field with Send, Stop
  and New chat. The field has a row of its own across the full width of the tab, with the
  buttons on the row below it, at every window size.
- The field and its buttons stay visible below the turns, on phones too. In a window less than
  500 px tall (a phone held sideways) the whole tab scrolls as one instead, with the field at
  its end. On phones, while Book chat is the open tab, the sidebar takes 60% of the screen
  height (articles keep 40%), so a few lines of the turns show above the controls.
- The question field is one line, like the follow-up field under AI articles, and takes at most
  1,000 characters. Enter sends; Enter that confirms an input-method composition does not; on
  phones the keyboard's action key says Send. Send is disabled while the field is empty or a
  reply is coming; Stop is enabled only while a reply is coming.
- Allow spoilers and Search the web are off whenever the reader opens a book (also after a
  reload) and keep their state through New chat.

### Chat state

- Turns live in browser memory only. Changing the selection, switching tabs, paging or jumping
  to a passage keeps the chat.
- New chat stops a reply that is coming, discards it and any question kept for Retry, and
  empties the turns, the field and a refusal message. A reload or opening another book does
  the same.

### What the question is about

- **Limit line**: "Reads up to page 12: “…he took the job”" (the page and the last 5 words
  ending at the last visible word); with no visible word "Reads up to the end of page 11", or
  "Reads nothing yet" on the first page; with spoilers on "Reads the whole book".
- **Subject**: the selection while its translation popup is open and all its words are visible
  (the words the popup shows, merged with a neighbouring popup); otherwise the screen. The
  subject line shows "About: …" with the selected words cut to 80 characters, or "About: the
  text on screen". Closing the popup, selecting something else or a page change ends the
  selection.
- The limit line, the subject line and the "Not sent to the AI" marks refresh after paging,
  scrolling, a jump, a page load, a change of selection or of Allow spoilers, opening or closing
  the sidebar, switching tabs and resizing the window.

### Sending and turns

- Send takes a snapshot of the question, page, visible range, selection and both checkboxes; a
  later page change does not alter that question. Retry asks the same question again as a new
  one from where the reader is now, exactly as Send would.
- A turn remembers the spoilers and web settings it was finally sent with and the limit the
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
  "p. 12 · Chapter 3 — preview", without the chapter part when there is none.
- Tapping a book passage jumps to its word, which lands on the top line. Before the jump the
  reader's exact place (page and first visible word) is saved as the place Back returns to,
  even after scrolling without the page buttons. After such a jump the tab shows "Back to where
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
  meaning search and the tab shows nothing about it.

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
  the prompt describe it. When the index is current but the runtime or model is missing or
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

### On the tab

- While the book's index waits or is being prepared, a line under the limit line shows a spinner
  and “Preparing meaning search for this book… 35%” (the first time on an installation:
  “Downloading the meaning-search model (about 120 MB) once…”). It refreshes every 3 seconds
  while Book chat is the active tab, also when the phone sidebar is collapsed; when a check
  fails the line keeps what it showed until the next one. When the index is ready the line
  disappears.
- Questions sent meanwhile are answered with the other tools, never refused or told to wait.
- After a failure the line shows “Meaning search is unavailable for this book: <reason>.” with
  Retry, which starts the build again; new questions do not restart a failed build.

## Web search

Web search uses [Brave's LLM Context
API](https://api-dashboard.search.brave.com/documentation/services/llm-context); there is no
provider choice in the app. Replacing it with sources that need no key is planned in
`specs/plans/book-chat-search-sources.md`.

### Key

- The Brave key follows the [key rules](ai-articles.md#keys): the reader's own key, entered on
  the AI keys page in a "Web search" section ("Book chat's Search the web uses this key."); in
  single-user mode without one, the server's (environment, then `.env`); in multi-user mode
  never the server's. llmbroker does not know this key, so lexiflux lists it and gives the
  hint: Brave Search API, Search plan, about $5 of free credit a month (about 1,000 searches),
  signup with a phone or card check. The AI keys page says own keys pay for AI articles and
  book chat's web searches.
- A key is available when, at Send, the reader has a saved key that can be decrypted or, in
  single-user mode only, the server has one. The key is read once per question.

### When the model may search the web

- Only when the question was sent with Search the web on and a key is available. Otherwise no
  web request is made and the question is answered with the book tools, never refused.
- When a question sent with Search the web on gets no web search for lack of a key, a line under
  the checkbox reads "Web search needs a Brave Search key — add one on the AI keys page". It
  stays until the checkbox is unticked or a later question gets web search.
- With spoilers off and Search the web on, under the checkbox: "The AI may know how this book
  ends, and web pages may reveal it."
- The prompt then tells the model: one web search per question, at most 100 characters; use it
  for other works, authors and background, not for this book's events, which the reader's copy
  settles; web pages are evidence of what they say, not of the reader's edition; never paste
  book text longer than a short quote into a query; with spoilers off, never search for what
  happens later in this book.

### What Brave receives

- Only the model's query, at most 100 characters after spaces are collapsed; a longer one is
  refused without a request and does not use up the question's search.
- One request per question, asking for at most 5 results. A further web search in the same
  question is not run and shows no progress line.
- The request waits at most 10 seconds and never past the question's time; with no time left it
  is not sent.
- The progress line reads “Searching the web for "…"…”; with spoilers off “Searching the web…”
  without the query, which could give the ending away. A query refused for its length still
  shows its progress line.

### What the model gets

- Each result with an http or https URL: its title (or the domain when there is none), URL and
  snippets joined and cut to 1,000 characters at a word end. The whole result is at most 6,000
  characters, results dropped from the end.
- Failures reach the model as text and the book tools keep working: the search key was refused
  (Brave answers 401 or 403), Brave is busy or out of credit (429 or 402), timed out, failed
  (anything else), and "no web results" only for a successful reply with none.
- A refused key also shows under the checkbox: "Brave refused the search key — replace it on the
  AI keys page". It stays until the checkbox is unticked or a later question gets web search.
  Both key lines link to the AI keys page in a new tab, so the chat stays.
- Web results are never stored or cached on the server; the same query in two questions makes
  two requests.

### Web results in the passages read

- Each result the model got joins the passages read in the order received. Web results have no
  labels; reading around a hit takes book hits only.
- The line reads "Web · domain — title — preview"; with spoilers off (as the question was sent)
  only "Web · domain", since a page title can give the ending away. With spoilers on it is a link
  that opens the page in a new tab without passing the reader's page as referrer; with spoilers
  off it is a button that opens the page the same way, so the URL is not shown on hover or long
  press. Opening it does not save the reader's place or show Back. Titles and previews are shown
  as text, never as HTML.

## What each outside service receives

| Service | Receives |
|---|---|
| Free-pool models (through llmbroker) | the book's title, author, language, the reader's language and position, the passage on screen, earlier turns, the question, and the book text and web results the tools returned — all within the limit |
| Brave | the model's web query (at most 100 characters), once per question, only with Search the web on and a key available |
| Hugging Face and PyPI | one download of the meaning-search model and its runtime per installation; no book text |

## Measured

The retrieval benchmark has 7 questions: an Alice question whose answer is four chapters
earlier, two variants of an unpublished Arthur story with the job scene told differently, the
Arthur story with the limit before that scene, a Russian question about a German text, an
unanswerable question, and a comparison with another novel. Each runs under 3 set-ups with
spoilers off and web search off. Each answer is scored 0 (wrong), 1 (partly right) or 2 (right
and useful), at most 14 per set-up. Two runs on 2026-12-18; the second with the instructions
that ask for word search before meaning search, forbid hit labels in the answer, and answer
comparisons with other books from general knowledge.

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
