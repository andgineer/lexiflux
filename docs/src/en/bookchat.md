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

For plot questions, the model can translate your description into up to five common
languages in your library. Lexiflux searches each language separately and combines
the results. Ask for a specific language to limit the matches.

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

In reader chat the limit applies only to the open book. If you ask about another book,
the AI can search its entire text, even past your saved place in that book.

## Other books

Ask about another book ("Is Marta's story in *The Keeper of Skerry Light* like this one?") and
the AI looks for it among your books ("Looking for “The Keeper of Skerry Light” in your
books…"):

- **Your Lexiflux library**: every book you can open, archived ones included. The AI searches
  such a book like the one you are reading ("Searching “Title” for "…"…"), and its passages join
  the passages read as "Title · Chapter — …". They are not links: opening that book would move
  your place in it.
- **Your Calibre library** is available in single-user mode if the Lexiflux server can read
  the library folder. Under **Library → Calibre**, choose **Detect automatically** to use
  Calibre's current library or **Use a different folder** to select one yourself.

Browsing the catalog and getting recommendations leave the books in Calibre. If reader chat
searches inside a Calibre-only book for words or passages, Lexiflux **automatically imports
a private, archived copy** and searches it for the same answer. You can find the copy under
**Library → Books → Archived**. Chat leaves the original in Calibre unchanged.

If the answer offers **Look inside**, click it to import the book and ask your question
again automatically. Check **Also add to the lexiflux library** first to show the book in
your regular list. Leave it unchecked to keep the copy archived.

**Ask Library** never imports books. To check a quote there, first send the book from
Calibre with **Send to Lexiflux** and open it in Lexiflux.

## Save an EPUB in Calibre

Search and indexing leave your Calibre files unchanged. To add an EPUB, quit Calibre,
check the folder under **Library → Calibre**, then choose **Show eligible books**.
Find the title, check the author and record ID, and click **Add EPUB**. Conversion runs
locally in the background. Check the result under **Save EPUBs to Calibre**.

Lexiflux keeps the original formats and skips records with an EPUB. For scans with
a searchable OCR copy, use **Searchable OCR copies → Add all OCR EPUBs to Calibre**
and keep the page open. OCR can contain mistakes. If the library is busy, close Calibre
and retry. After a file change, refresh the list before trying again. The next scan
uses the new EPUB. If indexing is paused, click **Resume** when ready.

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
| AI in reader chat | Your question, earlier turns allowed by your reading position and spoiler settings, your language, the open book's title, author and language, your position, the passage on screen and your selection. Searches can return excerpts from this book and other books, and Wikipedia articles when enabled. The AI also receives the connected Calibre catalog's size and can request pages of titles and authors. |
| AI in Ask Library | Your question, up to five language codes from accessible books, recent Library turns and previous results. When checking a quote, the AI can receive short excerpts from imported books up to your saved position. |
| AI in either chat when searching your library | Search coverage, matching titles, authors, sources, languages, tags, short descriptions, spellings and word counts, depending on the search. |
| Wikipedia | The search query written by the AI (up to 100 characters) and the language edition, only when **Search Wikipedia** is on in reader chat. |
| Local indexing | Lexiflux builds the indexes on your computer or server. The AI provider receives no book text during indexing. |

Both chats use the free model pool and need at least one free key (see [Keys](aimodels.md#keys)).
Your browser keeps each conversation separately. Lexiflux leaves folder paths, library and
book UUIDs, action links and full search indexes out of the search results sent to the AI.
