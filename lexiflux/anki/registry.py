"""One open Anki store per AnkiWeb account per process, opened lazily on the Anki loop."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import overload

from django.conf import settings

from lexiflux.anki import loop
from lexiflux.anki.store import AnkiStore

logger = logging.getLogger(__name__)

ANKI_HOME = Path(settings.BASE_DIR) / ".anki"


@dataclass
class _Entry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    store: AnkiStore | None = None
    # Kept so the next open is made by the same store, which remembers a rejected password.
    failed: AnkiStore | None = None
    error: str | None = None
    opening: bool = False


_entries: dict[str, _Entry] = {}
_exit_registered = False


def _entry(account: str) -> _Entry:
    global _exit_registered  # noqa: PLW0603
    if not _exit_registered:
        loop.on_exit(_close_at_exit)
        _exit_registered = True
    return _entries.setdefault(account, _Entry())


@overload
async def store_for(account: str, make_store: Callable[[], AnkiStore]) -> AnkiStore: ...


@overload
async def store_for(
    account: str,
    make_store: Callable[[], AnkiStore],
    *,
    still_wanted: Callable[[], bool],
) -> AnkiStore | None: ...


async def store_for(
    account: str,
    make_store: Callable[[], AnkiStore],
    *,
    still_wanted: Callable[[], bool] | None = None,
) -> AnkiStore | None:
    """The account's open store; the first caller opens it, every other caller awaits that.

    With still_wanted, checked under the lock, nothing is opened for an account no longer wanted.
    """
    entry = _entry(account)
    async with entry.lock:
        if still_wanted is not None and not await asyncio.to_thread(still_wanted):
            return None
        if entry.store is not None:
            return entry.store
        store = entry.failed or make_store()
        entry.opening = True
        try:
            await store.open()
        except Exception as exc:
            # Not cached: the next caller, an Anki page view included, tries again.
            entry.failed = store
            entry.error = str(exc) or type(exc).__name__
            raise
        finally:
            entry.opening = False
        entry.store, entry.failed = store, None
        entry.error = None
        return store


async def open_store(account: str) -> AnkiStore | None:
    """The account's store if it is already open; never opens one."""
    entry = _entries.get(account)
    return entry.store if entry is not None else None


def state(account: str) -> tuple[AnkiStore | None, bool, str | None]:
    """The open store, whether an open is running, and the last open's error."""
    entry = _entries.get(account)
    if entry is None:
        return None, False, None
    return entry.store, entry.opening, entry.error


async def release_store(
    account: str,
    after_close: Callable[[], None] | None = None,
) -> str | None:
    """Sync once at once, let the media sync finish, close; returns the sync's error, if any.

    Nobody can open the account's store again before after_close is done.
    """
    entry = _entry(account)
    async with entry.lock:
        store, entry.store = entry.store, None
        entry.failed = None
        entry.error = None
        if store is not None:
            try:
                await store.sync_now()
                await store.wait_for_media_sync()
            finally:
                await store.close()
        if after_close is not None:
            await asyncio.to_thread(after_close)
        return store.sync_error if store is not None else None


async def take_ankiweb_copy(account: str, make_store: Callable[[], AnkiStore]) -> AnkiStore:
    """Replace the local collection with AnkiWeb's; media and the media database stay."""
    entry = _entry(account)
    async with entry.lock:
        store, entry.store = entry.store, None
        if store is not None:
            try:
                await store.wait_for_media_sync()
            finally:
                await store.close()
        fresh = make_store()
        for path in (
            fresh.collection_path,
            fresh.collection_path.with_name(f"{fresh.collection_path.name}-wal"),
            fresh.collection_path.with_name(f"{fresh.collection_path.name}-shm"),
        ):
            path.unlink(missing_ok=True)
        entry.opening = True
        try:
            await fresh.open()
        except Exception as exc:
            entry.failed = fresh
            entry.error = str(exc) or type(exc).__name__
            raise
        finally:
            entry.opening = False
        entry.store, entry.failed = fresh, None
        entry.error = None
        return fresh


async def close_all() -> None:
    """Close every store without syncing, as a process exit does."""
    for entry in list(_entries.values()):
        async with entry.lock:
            store, entry.store = entry.store, None
            if store is not None:
                await store.close()
    _entries.clear()


def _close_at_exit() -> None:
    # Runs on the loop thread after the default executor is shut down: close directly.
    for entry in list(_entries.values()):
        store = entry.store
        if store is not None:
            try:
                store.close_now()
            except Exception:
                logger.exception("could not close an Anki collection at exit")
