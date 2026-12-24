import "fake-indexeddb/auto";
import { afterEach, expect, it, vi } from "vitest";
import { browserEnv } from "../src/places/env";
import { Places } from "../src/places/place";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("stores and sends a place with the browser's own storage, clock and network", async () => {
  const fetch = vi.fn(
    async (_url: string, _init: RequestInit) => new Response("", { status: 500 }),
  );
  // For good: its retries outlive the test.
  globalThis.fetch = fetch as typeof globalThis.fetch;
  const places = new Places({ userId: 1, deviceName: "browser" });
  await places.open("alice");
  expect(await places.move("alice", { page: 2, word: 3, scroll: 0 })).toBe(true);
  await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));

  const [url, init] = fetch.mock.calls[1];
  expect(url).toBe(`/api/places/alice/${localStorage.getItem("lexiflux-device")}`);
  expect(init).toMatchObject({ method: "PUT", headers: { "X-Lexiflux": "1" } });
  const later = new Places({ userId: 1, deviceName: "browser" });
  expect((await later.open("alice")).place).toEqual({ page: 2, word: 3, scroll: 0 });
});

it("wakes when the connection returns and when the page becomes visible", () => {
  const wake = vi.fn();
  browserEnv().onWake(wake);
  dispatchEvent(new Event("online"));
  expect(wake).toHaveBeenCalledTimes(1);
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  document.dispatchEvent(new Event("visibilitychange"));
  expect(wake).toHaveBeenCalledTimes(1);
  visibility.mockReturnValue("visible");
  document.dispatchEvent(new Event("visibilitychange"));
  expect(wake).toHaveBeenCalledTimes(2);
});

it("makes a UUID where randomUUID does not exist: plain http", () => {
  vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
  expect(browserEnv().newId()).toMatch(
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
  );
});

it("treats storage the browser refuses as absent", () => {
  vi.spyOn(globalThis, "localStorage", "get").mockImplementation(() => {
    throw new DOMException("refused", "SecurityError");
  });
  expect(browserEnv().localStorage).toBeNull();
});
