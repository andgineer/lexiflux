# Introduce a Lexiflux app home

A reader should be able to replace a checkout, upgrade Lexiflux or recreate a
container without losing books, reading positions, credentials or indexing work.
Keep Django's `BASE_DIR` as the source root. Introduce `APP_HOME` for writable
Lexiflux state. This plan covers the local server and Docker.

## 1. Resolve one home per installation

Add a small `lexiflux/app_home.py` module that works before Django loads. Return
an absolute path independent of the working directory. Expose it to the rest of
the app through Django settings. Resolving a path must have no filesystem side
effects. Use the existing environment selection in `lexiflux/environments/`.

| Environment | Default home |
| --- | --- |
| macOS | `~/Library/Application Support/Lexiflux` |
| Linux | `$XDG_DATA_HOME/lexiflux`, falling back to `~/.local/share/lexiflux` when unset, empty or relative |
| Windows | `%LOCALAPPDATA%\Lexiflux`, falling back to `~/AppData/Local/Lexiflux` |
| Docker | `/data` on a persistent volume |
| Tests and CI | A temporary directory per run and test worker, selected before app initialization |
| Koyeb | Keep PostgreSQL, deployment secrets and current static asset handling. Skip local migration. |

Local checkouts under one OS account share the default home. Document this before
rollout, especially for developers switching branches. Allow an explicit absolute
`--app-home` for a separate local instance or disposable development run. Pass it
through Invoke, management commands and the reloader. An explicit empty home starts
clean and never inherits checkout data. Avoid another environment variable or a
setting stored inside the directory it selects.

Add a read-only `manage app-home` diagnostic that prints the effective path,
selection method, legacy data detected and migration status. It must work before
the database exists and must never print secrets.

## 2. Map the data and isolate tests first

Keep existing relative names for the first release. Change each path at its source
so all readers and writers agree. Avoid copying the entire checkout.

| Relative to app home | Consumers and migration requirements |
| --- | --- |
| `db.sqlite3` | `environments/local.py` and `docker.py`. Preserve the complete Django database, including imported books, reading history and `BookMeaningIndex` vectors. |
| `.calibre/` | `language/book_chat/calibre.py`, `catalog_store.py` and `catalog_index.py`. Preserve the selected folder, every library index, saved batches, pause state and failures. Recreate worker locks. |
| `.speech/` | `speech/paths.py`. Preserve downloaded voice and E5 model files. Verify model manifests. Recreate temporary directories and rebuild private runtimes that contain absolute paths or fail a smoke test. |
| `.llmbroker/` | Local and Docker `LLMBROKER_HOME`. Preserve presets, usage and provider state. |
| `.anki/` | `anki/registry.py`. Preserve collections, media and sync state, including any SQLite databases. |
| `.env` | Route server-side file lookups through `language/broker.py:env_file()`. Preserve environment precedence and single-user restrictions for AI, Anki and speech settings. Never import secrets from another checkout into an existing home. |
| `.secret_key` | Preserve Docker's existing key alongside the database. Keep supplied secret overrides and the existing local key behavior. Verify saved credentials still decrypt. |

Leave templates, static builds, bundled resources, migrations, the Calibre plugin,
developer tools and virtual environments with the code. The original Calibre
library, its preferences and externally shared model directories stay where they
are. A home move must not change the library path used to name its index.

Set up isolation in `tests/django_settings.py`, `tests/conftest.py` and subprocess
fixtures before enabling migration or background workers. Replace direct references
to the checkout in real-model tests with an explicit test cache or read-only model
fixture. Run checks with sentinel files in a fake personal home and assert no test
reads, changes or imports them.

## 3. Migrate once, before opening the database

Use a bootstrap step shared by the local entry points and Docker startup. Run it
before Django opens SQLite, loads credentials, runs migrations or starts the WSGI
or ASGI indexer. Keep writes out of settings imports and `AppConfig.ready()`.
Ensure the reloader, multiple server processes and concurrent commands see one
consistent result.

1. Detect only the allowlisted legacy paths under the installation's source root.
   Require old Lexiflux servers and writers to be stopped for migration. Acquire an
   exclusive migration lock outside the destination, then recheck both locations.
2. For a fresh installation, create a private home and initialize normally. For a
   completed migration from the same checkout, use the home and ignore the retained
   originals. If an unrelated nonempty home and legacy data coexist, stop with both
   paths and recovery options. Never merge databases or silently prefer a new empty
   database. An unavailable or unwritable home must produce an actionable error.
3. For an upgrade, check free space first. Copy to a private staging area on the
   destination filesystem. Use SQLite's backup API for each database so committed
   WAL changes survive. Exclude transient locks, journal sidecars, sockets, scratch
   files and in-progress downloads. Preserve internal links safely and never follow
   links into unrelated directories. Keep secrets owner-readable only.
4. Verify SQLite integrity, expected tables and row counts, index coverage and
   saved batches. Verify copied files and key availability. Record the source,
   migration version and verification result without recording secret values.
5. Publish the verified result atomically. For an existing mount point such as
   `/data`, stage inside it and use a completion marker written last. On interruption,
   resume or discard only the migration's own partial files. Block normal startup
   until verification and publication finish.
6. Run normal Django migrations and start workers. Resume indexing from saved
   batches. Keep legacy data intact and report its location and disk usage. Explain
   when the reader can remove it after confirming the upgrade and making a backup.

**Recovery.** Before any new writes, an older release can run from the retained
originals after the new server stops. After new writes, preserve the current home
first. Restore a compatible backup or use a documented export procedure. Warn that
opening the old checkout database alone would lose access to newer changes.

## 4. Switch launchers, tooling and Docker together

- Update `manage.py`, `tasks.py`, environment settings and the storage consumers in
  section 2 in the same rollout. Have database shell and inspection tasks resolve
  the same database as Django. Quote paths with spaces and non-ASCII characters.
- Split first-run setup from destructive reset. Today `inv init-db` depends on
  `kill_db`. Make normal initialization idempotent. Restrict destructive development
  resets to an explicitly selected disposable home and show the target path.
  Never redirect the current `rm -f db.sqlite3` to a shared personal database.
- In `docker/Dockerfile`, remove image-build database initialization. In
  `docker/start.sh`, prepare the mounted home and its key before running migrations
  and initializing the default user. Never generate a replacement key for an
  existing encrypted database. Update `inv rundocker` to mount a named volume and
  resolve any host-side env file deliberately. Exclude legacy state and secrets
  from the Docker build context, including `.calibre/` and SQLite sidecars.
- Document how to stop an old container and copy its data and key from
  `/lexiflux` into a new volume **before** removing the container. A new image
  cannot discover an old container's writable layer. Test the upgrade with a real
  volume and a second container using that volume.
- Update README, installation and backup docs, AGENTS.md, and the
  [AI](../ai-articles.md), [Anki](../anki.md) and [Book Chat](../book-chat.md)
  specs. Include platform locations, diagnostics, isolation, migration conflicts,
  backup, restore and cleanup.

## 5. Release checks

- Test each platform resolver, environment selection and explicit home, including
  a read-only checkout and launch from another working directory.
- Exercise clean install, legacy-only, home-only, two conflicting checkouts,
  concurrent startup, low disk space, missing key, permission failure, interruption
  and a second startup. Verify retries neither overwrite user data nor repeat a
  successful migration.
- Upgrade a fixture with committed changes still in WAL, an encrypted test
  credential, Anki state, a paused partial Calibre index and installed E5 assets.
  Open the same book at its saved place, decrypt the test credential and run a
  semantic search. Resume indexing without recomputing completed batches.
- Rename the original checkout and launch a fresh copy against the migrated home.
  Confirm no writable state reappears alongside the code. Repeat for Docker
  container replacement. Check that Koyeb still uses PostgreSQL.
- Run `inv pre`, `python -m pytest tests -q`, `npm --prefix webapp test` and the
  Docker upgrade test. Use temporary homes and synthetic credentials throughout.
