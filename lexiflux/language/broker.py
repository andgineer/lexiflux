import asyncio
import atexit
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import llmbroker
from django.conf import settings
from django.db import connections
from llmbroker.standalone.secrets import parse_env_file

from lexiflux.language import key_store
from lexiflux.language.ai_models import OFFERED_MODELS

logger = logging.getLogger(__name__)

POOL_PRESET = "fast"

_lock = threading.Lock()
_broker: "RebuildableBroker | None" = None


def env_file() -> Path:
    return Path(settings.BASE_DIR) / ".env"


def serves_server_keys() -> bool:
    # Secrets from the environment and .env belong to whoever runs the server, not to its users.
    # Imported late: importing it while the broker module loads breaks the test database's setup.
    from lexiflux.lexiflux_settings import settings as lexiflux_settings  # noqa: PLC0415

    return bool(lexiflux_settings.lexiflux.skip_auth)


def server_refs() -> frozenset[str]:
    # What llmbroker.Secrets resolves: the environment, then .env, a blank value counting as unset.
    if not serves_server_keys():
        return frozenset()
    names = {name for name, value in os.environ.items() if value.strip()}
    try:
        values = parse_env_file(env_file().read_text(encoding="utf-8"))
    except OSError:
        values = {}
    names |= {name for name, value in values.items() if value.strip()}
    return frozenset(names)


def _outside_requests(call: Callable[..., Any], *args: Any) -> Any:
    try:
        return call(*args)
    finally:
        # The broker's worker threads never finish a request, where Django closes connections.
        connections.close_all()


class KeySecrets:
    """A user's own keys from lexiflux's database; the server's from the environment and .env."""

    def __init__(self, env: Path) -> None:
        self._server = llmbroker.Secrets(env)

    async def resolve(self, ref: str) -> str:
        scope, _, shared_ref = ref.rpartition("/")
        if not scope:
            if not serves_server_keys():
                raise KeyError(f"the server's keys serve single-user mode only: {ref!r}")
            return await self._server.resolve(ref)
        user_id = key_store.user_of(scope)
        value = None
        if user_id is not None:
            value = await asyncio.to_thread(
                _outside_requests,
                key_store.own_key,
                user_id,
                shared_ref,
            )
        if value is None:
            raise KeyError(f"no readable key for {ref!r}")
        return value

    async def refs(self, prefix: str = "") -> frozenset[str]:
        own = await asyncio.to_thread(_outside_requests, key_store.scoped_refs)
        return frozenset(ref for ref in own | server_refs() if ref.startswith(prefix))


class RebuildableBroker(llmbroker.Broker):
    def rebuild(self) -> None:
        # AsyncBroker.rebuild is public; the synchronous façade does not pass it through.
        self._run(self._async.rebuild())


def direct_aliases() -> list[str]:
    return [model.key for model in OFFERED_MODELS.values() if model.provider]


def pool_keys() -> dict[str, Any]:
    pool = llmbroker.curated_pool(home=settings.LLMBROKER_HOME)
    return dict(pool.for_preset(POOL_PRESET).keys)


def get_broker() -> llmbroker.Broker:
    global _broker  # noqa: PLW0603
    with _lock:
        if _broker is None:
            _broker = RebuildableBroker(
                settings.LLMBROKER_DATASOURCE,
                secrets=KeySecrets(env_file()),
                direct=direct_aliases(),
                home=settings.LLMBROKER_HOME,
            )
            atexit.register(_broker.close)
        return _broker


def refresh_keys() -> None:
    # A caller holds its keys until the broker rebuilds; a broker not built yet holds none.
    current = _broker
    if current is None:
        return
    try:
        current.rebuild()
    except Exception:
        logger.exception("Could not re-read the AI keys; the change applies at the next rebuild")


def llms_for(user: Any) -> llmbroker.LLMs:
    return get_broker().for_scope(key_store.scope_of(user.id)).for_preset(POOL_PRESET)
