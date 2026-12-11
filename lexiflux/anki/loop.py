"""One asyncio loop per process on a daemon thread, the way llmbroker's synchronous Broker runs."""

import asyncio
import atexit
import threading
from collections.abc import Coroutine
from typing import Any

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_exit_handlers: list[Any] = []


def get_loop() -> asyncio.AbstractEventLoop:
    global _loop  # noqa: PLW0603
    with _lock:
        if _loop is None:
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=loop.run_forever,
                name="lexiflux-anki-loop",
                daemon=True,
            )
            thread.start()
            _loop = loop
            atexit.register(_at_exit)
        return _loop


def run[T](coro: Coroutine[Any, Any, T], timeout: float | None = None) -> T:
    """Run a coroutine on the loop from Django code and wait for its result."""
    future = asyncio.run_coroutine_threadsafe(coro, get_loop())
    try:
        return future.result(timeout)
    except TimeoutError:
        future.cancel()
        raise


def submit(coro: Coroutine[Any, Any, Any]) -> None:
    """Start a coroutine on the loop without waiting for it."""
    asyncio.run_coroutine_threadsafe(coro, get_loop())


def on_exit(handler: Any) -> None:
    """Run a function on the loop thread at process exit, before the interpreter is gone."""
    _exit_handlers.append(handler)


def _at_exit() -> None:
    loop = _loop
    if loop is None or not loop.is_running():
        return

    def call_all() -> None:
        for handler in _exit_handlers:
            handler()

    done = threading.Event()

    def guarded() -> None:
        try:
            call_all()
        finally:
            done.set()

    loop.call_soon_threadsafe(guarded)
    done.wait(30)
