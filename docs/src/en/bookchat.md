# Book chat

Book chat answers questions about the book you are reading: who "he" is in the passage on
screen, how a character got where he is, whether this plot is like another novel's. It works
from your own copy of the book, so it also works for a book the AI has never seen.

## The tab

**Book chat** is the first tab of the `Sidebar` (the chat-bubble icon). It is there for every
book, also with nothing selected. It opens by default when you have no AI articles; otherwise
the first article opens, and Book chat is one tap away.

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
- "Reads up to the end of page 11", when no word is fully visible (a picture fills the screen),
  or "Reads nothing yet" on the first page.
- "Reads the whole book", with spoilers allowed.

What the limit guarantees, with spoilers off:

- **No book text past the limit is ever sent to the AI**: not the passage on screen, not a
  search result, not a chapter title. Searches only look at the text before the limit.
- The AI is told not to reveal or hint at anything later.

What it cannot guarantee:

- **The AI may know the book from elsewhere.** For a famous book it may know how it ends and let
  it slip, although it is told not to.
- **Web pages may reveal the ending** when Search the web is on. With spoilers off, the
  progress line does not show what the AI searched for, and a web source shows only its site,
  not its title; the page itself, once you open it, may still give the ending away.

## Search the web

With **Search the web** on, the AI may make one web search per question, for other works,
authors and background; the reader's copy, not the web, settles what happens in this book.
Web sources join the passages read ("Web · site — title — …"); tap one to open it in a new tab.

Web search needs a Brave Search key (see [Keys](aimodels.md#keys)). Without one the chat says
"Web search needs a Brave Search key" and answers from the book alone. Brave gives $5 of free
credit a month, about 1,000 searches.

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
on Windows. Elsewhere Book chat works without it, and the tab says nothing about it.

## What is sent where

| Who | What it receives |
|---|---|
| The free pool (the AI) | The book's title, author and language, how far you have read, the passage on your screen (at most its last 500 words), your question, the earlier questions and answers of this chat that are not marked "Not sent to the AI", the book excerpts its searches return, and the web results when Search the web is on |
| Brave Search | Only the short search query the AI writes (at most 100 characters), with your Brave key |
| Meaning search | Nothing leaves your computer: the model runs locally, and the book is never sent to a remote service to build its index |

Book chat uses the free pool only, never a paid model; it needs at least one free key (see
[Keys](aimodels.md#keys)). The chat itself is kept only in your browser.
