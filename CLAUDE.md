# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Development Commands

### Setup and Environment
- `uv` is used for Python package management - **NEVER use plain pip, always use uv**
- `. ./activate.sh` or `source ./activate.sh` - Set up development environment (note the space between . and ./activate.sh)
- **CRITICAL**: ALL Python-dependent commands (invoke, pytest, manage.py, etc.) MUST be run with `source ./activate.sh && <command>` in the same shell session
- **NEVER run invoke, pytest, or any Python commands without `source ./activate.sh &&` prefix**
- `source ./activate.sh && invoke init-db` - Initialize development database with sample data
- `source ./activate.sh && invoke buildjs` - Build the app (`webapp/`)
- `source ./activate.sh && invoke reqs` - Update requirements and install dependencies

### Running the Application
- `source ./activate.sh && invoke run` - Run development server with auto-login (127.0.0.1:8001), with `--build` it builds the app first, with `--tailscale` (needed once) it opens the server to your Tailscale devices at port 8444; `run`, `runssl`, `runcloud` and the Docker image's start apply pending migrations first
- `source ./activate.sh && invoke runssl` - Run with SSL for local development
- `source ./activate.sh && invoke runcloud` - Run in multi-user mode
- `source ./activate.sh && invoke shell` - Django shell
- `source ./activate.sh && invoke jupyter` - Run Jupyter notebook with Django shell_plus

### Testing and Quality
- `source ./activate.sh && invoke test` - Run Python tests with pytest and generate Allure report
- `source ./activate.sh && invoke selenium` - Run the Selenium smoke test (one way through the app; needs Docker)
- `source ./activate.sh && python -m pytest -m playwright tests` - Run the browser tests of the app and of the login, signup and error pages (headless; add `--headed` to watch). Needs `invoke buildjs` (again after every change in `webapp/`) and `playwright install chromium webkit`
- `source ./activate.sh && LEXIFLUX_READING_POINT_SOAK=20 python -m pytest tests/e2e_playwright/test_playwright_reading_point.py` - The reading point's browser tests 20 times over; no retries: a flaky one is a lost place until proven otherwise
- `source ./activate.sh && LEXIFLUX_REAL_LLM=1 python -m pytest -m real_llm tests` - Opt-in smoke of a real free-pool Article in the browser (free pool only, pool keys in `.env`)
- `source ./activate.sh && LEXIFLUX_REAL_NET=1 python -m pytest -m real_net tests` - Opt-in smoke of the kaikki.org pages the Wiktionary translator reads (a changed layout looks like "no entry" everywhere otherwise) and one real Wikipedia search for book chat
- `source ./activate.sh && LEXIFLUX_REAL_CALIBRE=1 python -m pytest -m real_calibre tests` - Opt-in check that book chat finds and reads one book from the real local Calibre library without changing it (read only; default tests only use a fake Calibre library)
- `source ./activate.sh && LEXIFLUX_REAL_E5=1 python -m pytest -m real_e5 tests` - Opt-in check of book chat's meaning search with the real E5 runtime and model (downloads them once into `.speech`)
- `source ./activate.sh && LEXIFLUX_BOOK_CHAT_BENCHMARK=1 LEXIFLUX_BOOK_CHAT_BENCHMARK_REPORT=/path/report.md python -m pytest -m book_chat_benchmark tests -s` - Opt-in book chat retrieval benchmark: real free pool, E5 and Wikipedia, about 30 questions (other books from the test database and a fake Calibre library); the report goes outside the repo (default: the temp folder)
- `source ./activate.sh && invoke pre` - Run pre-commit hooks (formatting, linting)
- `npm --prefix webapp test` - Type check and run the app's tests with Vitest; `LEXIFLUX_PLACE_SOAK=1` runs 20,000 random sequences of reading places instead of 500 (before a release)
- `npm --prefix webapp run build` - Build the app and check the size of its first load

### Database Operations
- `source ./activate.sh && invoke migrate` - Run Django migrations
- `source ./activate.sh && invoke kill_db` - Reset database
- `source ./activate.sh && invoke admin` - Create admin user (admin/admin)
- `source ./activate.sh && invoke user` - Create default auto-login user

### Book Import Commands
- `source ./activate.sh && ./manage import-epub <file_path>` - Import EPUB file
- `source ./activate.sh && ./manage import-html <file_path>` - Import HTML file
- `source ./activate.sh && ./manage import-text <file_path>` - Import plain text file
- `source ./activate.sh && ./manage import-url <url>` - Import web page from URL with image support
  - `--cleaning-level {aggressive,moderate,minimal}` - Content cleaning level
  - `--public` - Make book public
  - `--language <lang>` - Force language detection
  - Automatically downloads and stores images from the web page
  - Updates image URLs to use Django's serve_book_image view

## Architecture Overview

### Backend (Django)
- **Main App**: `lexiflux/` - Django application with models, views, and business logic
- **Models**: Core entities include Book, BookPage, Language, CustomUser, DevicePlace (where each of the reader's devices stopped in a book), ReadingLoc (the newest of them, for the library), TranslationHistory
- **Views**: Organized by feature in `lexiflux/views/` (reader, library, auth, language preferences, etc.)
- **Language Processing**: `lexiflux/language/` - Text processing, translation, and NLP features
- **Book Import**: `lexiflux/ebook/` - Support for EPUB, HTML, plain text, and URL imports
- **AI Integration**: llmbroker (`lexiflux/language/broker.py`): the free-tier pool plus direct paid models (`gpt-mini`, `gpt-fast`, `opus`); articles stream as NDJSON from `/translate/stream`; follow-up questions under a finished AI article stream from `/translate/ask` (free pool only, `lexiflux/language/follow_up.py`, `webapp/src/reader/followUps.ts`). Rules in `specs/ai-articles.md`
- **Book chat**: the reader's Chat (state in `webapp/src/reader/bookChat.ts`, its requests for meaning search and Look inside in `bookChatServer.ts`, the screen in `ChatPane.vue` and `ChatTurn.vue`) streams NDJSON from `/book/ask` (`lexiflux/views/book_chat_views.py`); `lexiflux/language/book_chat/` holds the spoiler limit (`scope.py`), the prompt (`prompt.py`, `Book chat.txt`), the free-pool tool loop (`chat.py`) and its tools (`tools.py`: `find_text`, `read_passage`, `search_book`, `find_book`, `search_wikipedia`); local E5 meaning search in `book_chat/meaning/` (its own runtime in `.speech`, one `BookMeaningIndex` per book); other books (`other_books.py`): the reader's lexiflux books, archived included, and, in single-user mode only, the local Calibre library read only (`calibre.py`), whose books Look inside imports, archived unless "Also add" is ticked (`look_inside.py`, `Book.archived`; the library's Archived filter); Wikipedia search with no key (`wikipedia.py`). Rules in `specs/book-chat.md`
- **Instant Anki**: `lexiflux/anki/` keeps a copy of each connected AnkiWeb account's collection (Anki's pylib, echo-words' store ported: `store.py` with the lock, sync schedule and writes, `notes.py` for the notes, `sync.py` for AnkiWeb, on one asyncio loop thread `loop.py`, per account `registry.py`; logins in `accounts.py`, lookups to cards in `instant.py`); the Anki settings connect AnkiWeb. Rules in `specs/anki.md`
  - Recordings for cards and the popup's play button (`/pronounce`) come from one speech worker (`lexiflux/speech/worker.py`) through a throwaway cache of WAV files per (language, looked-up text), shared by all users (`lexiflux/speech/recording_cache.py`); play presses jump the queue
- **Inline translation**: three translators in `lexiflux/language/translation.py` (`AVAILABLE_TRANSLATORS`): `LLMTranslation` (default, free pool, 3 s limit), `Wiktionary` (online: a simplemma lemma plus the kaikki.org per-word pages, cached 30 days in the `WiktionaryPage` table; `lexiflux/language/wiktionary.py`), `Google` (JSON endpoint over httpx). No fallback between them. Rules in `specs/inline-translation.md`

### Frontend Architecture
- **App** (`webapp/`, Vue 3, Pinia, Vite): all screens: the library at `/` and `/library` with adding and editing books under it, the reader at `/reader`, the settings under `/settings`; the library and the reader also work offline; built by `invoke buildjs` into `lexiflux/static/lexiflux/app/` (not in git) and served by `lexiflux/views/app_views.py` with `/sw.js`, `/api/boot`, `/api/library`, `/api/books/<code>/text` (other JSON endpoints in the views of their feature); books kept on the device in `webapp/src/books/`, reading places in `webapp/src/places/`, the reader in `webapp/src/reader/` and `webapp/src/views/ReaderView.vue`, the settings in `webapp/src/settings/` (not saved on the device); the built page carries a Content-Security-Policy that allows only our own origin; its build fails when the first load is over 120 KB. Rules in `specs/offline.md` and `specs/reading-point.md`
- **Django templates** (`lexiflux/templates/`): login, signup and error pages with the app's look (`pages.css`, put into the app's build from `webapp/src/assets/`), and the alerts the server puts into the reader
- **Reader modules** (`webapp/src/reader/`):
  - `viewport.ts` - The page's words on the screen: visible range, scrolling to a word
  - `reading.ts` - Opening a book, page turns, jumps, when the place is stored
  - `translate.ts` - The popup and the articles, waiting for a connection
  - `readerSettings.ts` - Font and display preferences
  - `TranslationSpanManager.ts` - Manages translation overlays

### Key Features
- **Multi-format Book Reading**: EPUB, HTML, plain text, web pages with full image support
- **Real-time Translation**: Click-to-translate with multiple AI models
- **Language Learning**: Vocabulary tracking, Anki export, lexical analysis
- **Reading Progress**: The place of every device, Back/Forward, offline
- **Multi-language Support**: Interface and content in multiple languages
- **Image Handling**: Automatic download and storage of images from web imports

### Database Design
- SQLite for development, configurable for production
- Custom user model with language preferences
- Book content stored as pages with word-level indexing
- Translation history and vocabulary tracking
- Reading places with word-level accuracy, one per device

### Testing Strategy
- **Python Tests**: pytest with Django integration, coverage reporting
- **JavaScript Tests**: Vitest in `webapp/tests/`
- **E2E Tests**: one Selenium smoke test; Playwright (`tests/e2e_playwright/`) for every screen (Chromium and WebKit), the streaming AI panels and the inline popup, with `stream_article` and the pool replaced by scripted fakes; tests never reach kaikki.org (an autouse fixture refuses it; `tests/kaikki.py` serves the recorded pages in `tests/resources/wiktionary/`)
- **Test Data**: Sample books and fixtures in `tests/resources/`
- **CI/CD**: GitHub Actions with Allure reporting

### Development Patterns
- Use `@api_login_required` for JSON endpoints (401 as JSON) (`@smart_login_required` redirects to the login page instead)
- Follow Django REST patterns for API endpoints
- TypeScript interfaces for type safety
- Screens are Vue components in `webapp/`; the server answers them with JSON
- Slow work started by a request runs in the background (`lexiflux/background.py`)
- Images stored as BLOBs in BookImage model, served via serve_book_image view
- URL imports automatically download and rewrite image references

### Configuration
- **Environment-based settings**: `lexiflux/environments/` with auto-detection via `LEXIFLUX_ENV`
  - `local` - Local development with SQLite and auto-login
  - `docker` - Local Docker with SQLite and simplified static serving
  - `koyeb` - Production deployment with PostgreSQL
- Offered AI models and their knobs in `lexiflux/language/ai_models.py`; users' own API keys are entered on the AI Keys page and stored encrypted in lexiflux's database (`lexiflux/language/key_store.py`); the server's keys come from the environment or `.env` and are the fallback in single-user mode only; multi-user mode never uses them (rules in `specs/ai-articles.md`)
- Translation prompts in `lexiflux/resources/prompts/` (the popup's LLM translation uses `Inline translation.txt`)
- Docker support with compose file for services (docker-compose.yml for Selenium tests only)
- Separate docker-compose.postgres.yaml for PostgreSQL debugging (not for regular tests)

## Important Notes
- Auto-login is enabled in development via `LEXIFLUX_SKIP_AUTH=true`
- SSL certificates can be generated with `invoke keygen` or `invoke mkcert`
- **ALL documentation and code comments MUST be in English** - this is a strict project requirement

## Releases
- `source ./activate.sh && invoke ver-release|ver-feature|ver-bug` - Release the current commit (`--dry-run` only previews the tag)
- **The Git tag `vX.Y.Z` is the version; no committed file holds it.** The command tags the current pushed commit and pushes only the tag, so a release has no commit or test run of its own
- `dockerhub.yml` looks up the CI run of that exact commit on the default branch, waits for it if needed, and publishes the image and the GitHub release only if it passed. After a failed or cancelled run, rerun CI, then the failed publish job
- A container has no Git data and `./manage update` copies code from Git, so the version comes with the built app: the image and the release archive both have it in `static/lexiflux/app/release.txt`. Code that has neither (Koyeb) says `0.0.0`

## CRITICAL KOYEB ENVIRONMENT RULES
1. **NEVER use the main .venv environment** (activated by activate.sh) for koyeb testing
2. **ALWAYS use separate .venv-koyeb environment** for koyeb dependencies and testing
3. **NEVER use plain pip** - ALWAYS use `uv pip` (even in .venv-koyeb environment)
4. **Koyeb testing pattern**: `source .venv-koyeb/bin/activate && uv pip install ...` (NOT pip install)
