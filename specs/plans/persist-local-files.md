# Save local Lexiflux data and keys

Status: waiting for confirmation. Nothing below has been done. This file is itself uncommitted.

## Problem
Git ignores all of these, so a fresh clone does not have them:

- **`.env`**: API keys and two AnkiWeb logins. The app's AI and Anki features need them.
- **`db.sqlite3`** (28 MB): the local library, with 1,016 book pages, reading positions, looked-up articles and translation history. No scheduled backup covers it. The latest archive of all projects is from 2026-10-22.
- **`.speech/recordings`** (2.7 MB) and **`.calibre/ocr`** (2.9 MB): prepared audio and recognized book text. They can be produced again, at the cost of time.

Not worth saving: `.anki/` (770 MB, a copy of the AnkiWeb collections), the large `.calibre` index (480 MB), `.speech/cache` and `.speech/data`, `.venv-koyeb/`, `ssl_certs/`, `docs/codemie/`, `staticfiles/`. They look re-downloadable or regenerable; confirm that Anki has no unsynced changes before dropping its folder.

`specs/plans/app-home.md` was staged but not committed when this was written. It may belong to work in progress, so this plan does not touch it.

## Options
- **Bitwarden for keys, nightly backup for data:** a script copies the database, recordings and OCR text to OneDrive, like the existing Phrase Gym backup.
- **One copy before the move:** the same files, copied once by hand.
- **Leave as is:** start with an empty library.

| Situation | Nightly backup | One copy | Leave as is |
|---|---|---|---|
| New laptop | Library as of last night | Library as of the copy | Empty library |
| Laptop fails next month | Lose at most a day | Lose everything since the copy | Lose everything |
| Cost | One small script, about 35 MB a copy | A few minutes | None |

## Recommendation
**Bitwarden for `.env` and a nightly backup for the data.** The library changes daily, so a single copy is soon out of date.

## Steps after confirmation
1. You save `.env` as a Bitwarden secure note.
2. In `linux-conf`, add `osx/lexiflux_backup.sh`, modelled on `phrase_gym_backup.sh`: `sqlite3 db.sqlite3 ".backup ..."`, never a plain copy of a live database; add the two folders; archive to OneDrive; keep the last 7.
3. Add it to `copy_scripts.sh` and the crontab, and email on failure.
4. Commit `app-home.md` from the session that created it.
5. Verify: restore an archive to a temporary folder, run `PRAGMA integrity_check`, and compare book and page counts.

## Confirm
Add the nightly Lexiflux backup to OneDrive, with `.env` kept in Bitwarden?
