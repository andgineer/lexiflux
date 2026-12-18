# Plan — book chat search without a reader's key

**Goal.** Book chat's "Search the web" works for every reader with no key, no account and
no sign-up. Brave is dropped: it gives nothing without a personal key. The sources are
chosen by evidence (steps 1–3), then phase 4 of [book-chat.md](../book-chat.md) is reworked
(step 4).

## 1. Candidates

Reference sources:

- **Wikipedia**: MediaWiki search plus page extracts, every language edition. Authors,
  series, plots, comparisons between books.
- **Wikidata**: author and work facts such as dates, series order, original language and
  translations.

Book catalogs and libraries:

- **Open Library**: search and works/authors API. Descriptions, subjects, editions, other
  works by the author, borrowing modern books.
- **Internet Archive**: advanced search and full-text search. Digitized books, older
  criticism.
- **Project Gutenberg**, through Gutendex: public-domain titles and authors, full texts of
  classics.
- **Standard Ebooks**: OPDS catalog of curated public-domain EPUB editions.
- **DOAB**: open-access academic books, including literary studies.
- **OpenStax**: university textbooks.
- **LibriVox**: catalog of free audiobooks.
- **Z-Library**: modern fiction, nonfiction and foreign-language books, EPUB.
- **Library Genesis (LibGen)**: scientific and technical books, textbooks.
- **WeLib**: general book search, similar to Anna's Archive.
- **Anna's Archive**: search across LibGen, Z-Library and others. Not on your list, but
  WeLib is described relative to it, so it is checked too.
- **My Anonamouse**: ebooks and audiobooks, a private torrent community.

## 2. Facts to collect for each (one research session, no lexiflux code)

- **Access.** Can a server query it with no key, no account and no invite? If it needs a
  login, can lexiflux use one shared server account, or must each reader have their own?
  Each reader having their own is disqualifying.
- **Interface.** Is there an official API, a feed (OPDS, JSON) or only HTML pages? Is
  scraping needed? How often does the layout change?
- **Stability.** Domain changes and mirrors (Z-Library, LibGen, WeLib and Anna's Archive
  move often), uptime, and Cloudflare or captcha walls that block a server.
- **Limits.** Rate limits, required client identification (Wikipedia asks for a
  User-Agent; send a generic app name with the public project link, nothing personal),
  terms of use.
- **Coverage.** Which languages, and what a hit gives: description, summary, full text,
  or just a file listing.
- **Latency** of one search from this machine.
- **Spoilers.** Do titles or snippets carry plot endings?

## 3. Try them on book chat questions

- Questions from the benchmark's kinds:
  - compare with The Wonderful Wizard of Oz;
  - other books in a series;
  - the author's background;
  - publication facts;
  - a Russian question about a German book;
  - "what do critics say about chapter N".
- For each source, record:
  - useful results in the top 5;
  - text the model can actually use (a summary or passage, not just a download link);
  - spoilers in titles or snippets;
  - latency.
- Real requests to the keyless sources need no key and spend no reader quota. Run them
  from the research session.

## 4. Decide, then rework phase 4

- Bring the choice with facts, options, a table and one recommendation. Expected shape:
  - Wikipedia as the main source;
  - a book source (Open Library, Anna's Archive or LibGen) added only where step 3 shows it
    answers questions Wikipedia doesn't;
  - sources that only list files or need an account dropped.
- Rewrite phase 4's rules:
  - the chosen sources and one tool for the model, or one per source;
  - the attribution line on each result;
  - the switch's label;
  - the spoilers-off rules are kept (source and article name only, search words hidden,
    a button instead of a link).
- Remove the Brave key row and its hint from the AI keys page, and remove the AI-keys
  exception from specs/ai-articles.md.
- Run a readiness check of the new rules against the code, then one implementer session,
  then one review against the rules.
- Update the English and Russian reader guides and CLAUDE.md: the real_net line covers
  the new sources instead of Brave.
- Keep the test that no outside request happens when the switch is off.

## 5. Unchanged meanwhile

- Phases 1–3 (book search, reader screen, meaning search).
- No free models are switched off in lexiflux. The free list changes when llmbroker's
  refreshed preset is released ([llmbroker plan](../../../llmbroker/specs/plans/freetier-speed.md)).
