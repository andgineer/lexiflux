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

## Checks

`source ./activate.sh && invoke pre`, `invoke test`, and the Playwright tests. The rules in
`specs/ai-articles.md` do not change. Delete this plan once merged.
