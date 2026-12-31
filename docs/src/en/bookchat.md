# Book chat

Book chat answers questions about the book you are reading: who "he" is in the passage on
screen, how a character got where he is, whether this plot is like another novel's. It works
from your own copy of the book, so it also works for a book the AI has never seen.

## Find a book before opening it

Open **Library → Ask Library** and try “Which books have a plot like The Black Arrow?”
It searches your books, including Archived, and a connected Calibre collection.
Filters on the Books tab apply only to the list. Ask “Which of those do I have in Russian?”
or specify “only in Lexiflux” to narrow the results. **Search coverage** shows how many
books have word counts and meaning search. Similarity alone cannot confirm a character name.

**Open in Lexiflux** resumes your place and keeps archived books archived. For a Calibre-only
book, click **Show in Calibre**, select **Send to Lexiflux** on the desktop toolbar and return.
Use **Find manually** if the desktop is elsewhere, then **Refresh results**. Connect or
change the local collection and check progress under **Library → Calibre** in single-user mode.

Plugin 1.2.0 and later send the library and book IDs so Lexiflux can recognize an import
before indexing finishes. With older plugins, both copies must have identical indexed text
in the same language. If the card still says **Show in Calibre** after a successful import,
open the book from **Books**.

Library chat needs a connection and an AI model. **Stop** cancels the request and **New chat**
clears the conversation. The model receives the question, recent turns, matching titles,
authors, languages, descriptions and counts. For quotes, it can check short excerpts up to
your saved position in imported books. Library chat never imports a book or shares your
conversation with reader chat. Indexing runs locally.

## The chat

The **Chat** button is in the reader for every book, also with nothing selected; with words selected
it asks about them. The chat needs a connection.

Type a question (up to 1,000 characters) and press Enter or **Send**. The AI gets the passage
on your screen and decides itself whether that is enough or whether to search the book. While
it searches, the question shows what it is doing ("Searching the book for "job"…"). **Stop**
drops the answer that is coming; **Retry** asks the same question again from where you are now.
**New chat** starts an empty chat. The chat stays while you turn pages, select words or jump
around the book, and is gone when you reload the page or open another book.

- **About:** says what the question is about: the words selected in the translation popup, or
  "the text on screen".
- Under each answer, **the passages read** list what the AI read in the book, one line each
  ("p. 12 · Chapter 3 — …"). Tap one to jump there; **Back to where you were** returns to your
  place.
- An earlier question marked **Not sent to the AI** was asked further on in the book (or with
  spoilers allowed, which are now off): it stays visible but is not sent with new questions.

## Spoilers

**Allow spoilers** is off whenever you open a book. Under it a line says how far the AI may read:

- "Reads up to page 12: “…he took the job”": up to the last word fully visible on your screen.
- "Reads up to the end of page 11", when no word is fully visible (a picture fills the screen):
  the nearest earlier page with text; "Reads nothing yet" when no earlier page has text.
- "Reads the whole book", with spoilers allowed.

What the limit guarantees, with spoilers off:

- **No book text past the limit is ever sent to the AI**: not the passage on screen, not a
  search result, not a chapter title. Searches only look at the text before the limit.
- The AI is told not to reveal or hint at anything later.

What it cannot guarantee:

- **The AI may know the book from elsewhere.** For a famous book it may know how it ends and let
  it slip, although it is told not to.
- **Wikipedia articles may reveal the ending** when Search Wikipedia is on. With spoilers off,
  the progress line does not show what the AI searched for, and an article shows only its title,
  without its opening lines; the article itself, once you open it, may still give the ending
  away.

The limit covers only the book you are reading. Another book your question names is read
whole: if you ask about it, you have most likely read it.

## Other books

Ask about another book ("Is Marta's story in *The Keeper of Skerry Light* like this one?") and
the AI looks for it among your books ("Looking for “The Keeper of Skerry Light” in your
books…"):

- **Your Lexiflux library**: every book you can open, archived ones included. The AI searches
  such a book like the one you are reading ("Searching “Title” for "…"…"), and its passages join
  the passages read as "Title · Chapter — …". They are not links: opening that book would move
  your place in it.
- **Your Calibre library**, when you run Lexiflux for yourself alone on the computer where
  Calibre is (Lexiflux finds the library Calibre uses, with no setting; it never changes it).
  Lexiflux in Docker or in multi-user mode does not look in Calibre.

A book only in Calibre is answered from what the AI knows about it, and under the answer you
get an offer: "“Title” by Author is in your Calibre library." with **Look inside** and **Also
add to the lexiflux library** (unticked).

- **Look inside** reads the book's file from Calibre ("Reading “Title” from Calibre…", then
  "Preparing meaning search for “Title”… 35%" where meaning search works) and then asks your
  question again by itself, marked "Asked again with “Title”"; the offer then reads "Read —
  asked again below". Formats other than EPUB, HTML and plain text are converted with Calibre's
  own converter when Calibre is installed. If the book cannot be read, the offer says "Couldn't
  read this book."
- With **Also add to the lexiflux library** unticked, the book is kept **archived**: hidden in
  your library, but found by the next question about it without asking again. Ticked, it
  becomes an ordinary book of your library.

## Archived books

Every book you own has an **Archived** setting in its book settings (the pencil
beside it in the library). An archived book is hidden from your library; the **Archived** filter
there shows it. Otherwise an archived book is an ordinary book: it opens, reads and is searched by Book chat as usual. Archiving does not
hide a public book from other readers; making it private does.

## Search Wikipedia

With **Search Wikipedia** on, the AI may search Wikipedia twice per question, for other works,
authors and background; your copy, not Wikipedia, settles what happens in this book. It
searches the Wikipedia of the book's language, of your language, or English. Articles join the
passages read ("Wikipedia (de) · Title — …"); tap one to open it in a new tab. Search Wikipedia
is off whenever you open a book and needs no key or account.

## Meaning search

Book chat can also find a scene when you do not know the words the book uses ("how did he get
this job?" when the book says "the post was his"), in any language. For that it prepares a
search index of each book once, on your computer (or your server), with a small model that runs
there too:

- The first time on this installation, Lexiflux downloads the model (about 120 MB) and the
  program that runs it, once, into its own folder. Book chat shows "Downloading the
  meaning-search model (about 120 MB) once…".
- Then, at the first question about a book, it prepares that book: "Preparing meaning search
  for this book… 35%". The model runs at the lowest priority on at most two CPU threads.
- Questions sent meanwhile are answered anyway, with the ordinary search.
- If preparing fails, the line says why, with **Retry**.

Meaning search works on Apple silicon Macs with macOS 14 or later, on Linux (also in Docker) and
on Windows. Elsewhere Book chat works without it, and the chat says nothing about it.

## What is sent where

| Who | What it receives |
|---|---|
| The free pool (the AI) | The book's title, author and language, how far you have read, the passage on your screen (at most its last 500 words), your question, the earlier questions and answers of this chat that are not marked "Not sent to the AI", the book excerpts its searches return (also from your other books), and the Wikipedia articles when Search Wikipedia is on |
| Wikipedia | Only the short search query the AI writes (at most 100 characters) and which language's Wikipedia to search; nothing about you |
| Your other books and Calibre | Nothing leaves your computer except the excerpts the AI's searches return, as above |
| Meaning search | Nothing leaves your computer: the model runs locally, and the book is never sent to a remote service to build its index |

Book chat uses the free pool only, never a paid model; it needs at least one free key (see
[Keys](aimodels.md#keys)). The chat itself is kept only in your browser.
