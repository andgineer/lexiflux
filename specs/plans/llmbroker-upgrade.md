# Upgrade llmbroker and remove two workarounds

**Blocked by** the llmbroker release that adds `Broker.rebuild()` and `Secrets.refs()`; both are
absent from 1.13.3. Upgrading alone breaks nothing: the steps below remove code llmbroker makes
unnecessary.

## 1. Upgrade

Raise the minimum in `requirements.in` and `requirements.koyeb.in` to that release, then
`source ./activate.sh && invoke reqs`.

## 2. Use the broker's own `rebuild()`

In `lexiflux/language/broker.py`:

- delete `RebuildableBroker` and construct `llmbroker.Broker` in `get_broker()`;
- annotate `_broker` as `"llmbroker.Broker | None"`.

In `tests/test_broker.py` the `fresh_broker` fixture patches
`lexiflux.language.broker.llmbroker.Broker` instead of `RebuildableBroker`; without that, the 7
tests that use it fail.

## 3. Let llmbroker list the server's keys

In `lexiflux/language/broker.py`, `server_refs()` stops reading the environment and `.env`
itself. Its callers stay unchanged. `refs()` is a coroutine and `server_refs()` can be called on
a thread with a running event loop (Playwright tests), so it runs on a thread of its own:

```python
def server_refs() -> frozenset[str]:
    if not serves_server_keys():
        return frozenset()
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, llmbroker.Secrets(env_file()).refs()).result()
```

`KeySecrets.refs()` asks the resolver it already holds:

```python
async def refs(self, prefix: str = "") -> frozenset[str]:
    own = await asyncio.to_thread(_outside_requests, key_store.scoped_refs)
    server = await self._server.refs(prefix) if serves_server_keys() else frozenset()
    return server | {ref for ref in own if ref.startswith(prefix)}
```

Remove the `os` and `parse_env_file` imports; add
`from concurrent.futures import ThreadPoolExecutor`.

## 4. Read the in-depth bench's token usage from llmbroker

This step waits for the first llmbroker release after 1.14.0, where a direct stream carries
`usage`. Steps 1–3 do not need it; raise the minimum again when it is out.

`stream_direct()` in `experiments/context_bench.py` opens the request and reads the provider's
events itself, through llmbroker's internal modules. It already fails on the pinned 1.13.1:
`llmbroker.chat` has no `build_chat_request`, and `aiter_chat_chunks` and `parse_stream_chunk`
take the wire as a further argument. The public stream replaces all of it and calls each model through
the API its config names. Add `import contextlib` and `from llmbroker import AsyncDirectClient`:

```python
async def stream_direct(http, cfg, key: str, messages: list[dict], params: dict, timeout: float) -> dict:
    client = AsyncDirectClient(
        base_url=cfg.base_url, model=cfg.model, api_key=key, api=cfg.api, client=http,
    )
    started = time.monotonic()
    first: float | None = None
    parts: list[str] = []
    async with (
        asyncio.timeout(timeout),
        contextlib.aclosing(client.stream(messages=messages, timeout=timeout, params=params)) as stream,
    ):
        async for delta in stream:
            if first is None:
                first = time.monotonic() - started
            parts.append(delta)
    return {
        "first_s": round(first, 3) if first is not None else None,
        "total_s": round(time.monotonic() - started, 3),
        "text_raw": "".join(parts),
        "usage": dataclasses.asdict(stream.usage) if stream.usage else None,
    }
```

An empty answer raises `InvalidProviderResponseError` from the stream itself, and its `usage`
says what that answer spent. In the saved `usage`, `extra` now also holds the nested counts, such
as `{"output_tokens_details": {"reasoning_tokens": 3}}`; `_sol_cost()` reads the same two fields.

The stream does not report the service tier the provider granted, so new records have no
`service_tier`: drop it from the line `report` prints. The cost does not depend on it, because
`_sol_cost()` always uses the priority price.

## Checks

`source ./activate.sh && invoke pre`, `invoke test`, and the Playwright tests. The rules in
`specs/ai-articles.md` do not change. Delete this plan once merged.
