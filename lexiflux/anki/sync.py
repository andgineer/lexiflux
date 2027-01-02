"""The AnkiWeb side of a collection: its login, its syncs and its one-way transfers."""

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from anki.collection import Collection
from anki.sync import SyncAuth
from anki.sync_pb2 import SyncCollectionResponse, SyncStatusResponse

from lexiflux.anki.notes import AnkiError

logger = logging.getLogger(__name__)


class FullSyncRequiredError(AnkiError):
    """Anki requires a destructive one-way transfer that must be resolved manually."""

    def __init__(self) -> None:
        super().__init__("Anki requires a one-way full sync — resolve it manually")


class LoginRequiredError(AnkiError):
    """AnkiWeb refused the stored key and there is no password to log in again with."""

    def __init__(self) -> None:
        super().__init__("AnkiWeb needs you to log in again")


class LoginRejectedError(AnkiError):
    """AnkiWeb rejected this username and password; they are not tried again until changed."""

    def __init__(self) -> None:
        super().__init__("AnkiWeb rejected the username or password")


class SyncBackend(Protocol):
    """The only network-capable part of the store; tests replace this boundary."""

    def login(
        self,
        collection: Collection,
        username: str,
        password: str,
        endpoint: str | None,
    ) -> SyncAuth: ...

    def sync_collection(
        self,
        collection: Collection,
        auth: SyncAuth,
    ) -> SyncCollectionResponse: ...

    def sync_status(
        self,
        collection: Collection,
        auth: SyncAuth,
    ) -> SyncStatusResponse: ...

    def full_download(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
    ) -> None: ...

    def full_upload(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
    ) -> None: ...

    def media_sync_status(self, collection: Collection) -> bool: ...


class PylibSyncBackend:
    """Calls Anki's own synchronization implementation without a GUI."""

    def login(
        self,
        collection: Collection,
        username: str,
        password: str,
        endpoint: str | None,
    ) -> SyncAuth:
        with _logged(collection, "login"):
            return collection.sync_login(username, password, endpoint)

    def sync_collection(
        self,
        collection: Collection,
        auth: SyncAuth,
    ) -> SyncCollectionResponse:
        with _logged(collection, "sync") as log:
            response = collection.sync_collection(auth, sync_media=True)
            log.result = SyncCollectionResponse.ChangesRequired.Name(response.required)
            return response

    def sync_status(
        self,
        collection: Collection,
        auth: SyncAuth,
    ) -> SyncStatusResponse:
        with _logged(collection, "sync status") as log:
            response = collection.sync_status(auth)
            log.result = SyncStatusResponse.Required.Name(response.required)
            return response

    def full_download(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
    ) -> None:
        self._full_transfer(collection, auth, server_usn, upload=False)

    def full_upload(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
    ) -> None:
        self._full_transfer(collection, auth, server_usn, upload=True)

    def media_sync_status(self, collection: Collection) -> bool:
        active = bool(collection.media_sync_status().active)
        if not active:
            logger.info("AnkiWeb [%s] media sync: idle", _account_of(collection))
        return active

    def _full_transfer(
        self,
        collection: Collection,
        auth: SyncAuth,
        server_usn: int,
        *,
        upload: bool,
    ) -> None:
        collection.close_for_full_sync()
        try:
            with _logged(collection, "full upload" if upload else "full download"):
                collection.full_upload_or_download(
                    auth=auth,
                    server_usn=server_usn,
                    upload=upload,
                )
        finally:
            collection.reopen(after_full_sync=True)


def _account_of(collection: Collection) -> str:
    return Path(collection.path).parent.name


class _Log:
    result = "ok"


@contextmanager
def _logged(collection: Collection, action: str) -> Iterator[_Log]:
    """One AnkiWeb request in the log, by account folder, never by login or key."""
    account = _account_of(collection)
    log = _Log()
    started = time.monotonic()
    logger.info("AnkiWeb [%s] %s ...", account, action)
    try:
        yield log
    except BaseException as exc:
        logger.warning(
            "AnkiWeb [%s] %s failed after %.1f s: %s",
            account,
            action,
            time.monotonic() - started,
            exc,
        )
        raise
    logger.info(
        "AnkiWeb [%s] %s: %s in %.1f s",
        account,
        action,
        log.result,
        time.monotonic() - started,
    )


def follow_endpoint(auth: SyncAuth, endpoint: str) -> SyncAuth:
    if not endpoint or endpoint == auth.endpoint:
        return auth
    return SyncAuth(hkey=auth.hkey, endpoint=endpoint)
