import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { installOfflineWorker } from "../src/offlineWorker";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

class Worker extends EventTarget {
  state = "installing";
  become(state: string): void {
    this.state = state;
    this.dispatchEvent(new Event("statechange"));
  }
}

function container(register: () => Promise<unknown>) {
  const spy = vi.fn(register);
  return { spy, worker: { register: spy } as unknown as ServiceWorkerContainer };
}

test("a lost script is asked for again until it arrives", async () => {
  let lost = 2;
  const { spy, worker } = container(async () => {
    if (lost-- > 0) throw new TypeError("Failed to fetch");
    return { active: {} };
  });
  await installOfflineWorker(worker);
  await vi.advanceTimersByTimeAsync(120_000);
  expect(spy).toHaveBeenCalledTimes(3);
});

test("an installation that failed halfway is done again", async () => {
  const workers = [new Worker(), new Worker()];
  let next = 0;
  const { spy, worker } = container(async () => ({ active: null, installing: workers[next++] }));
  void installOfflineWorker(worker);
  await vi.advanceTimersByTimeAsync(0);
  workers[0]!.become("redundant");
  await vi.advanceTimersByTimeAsync(10_000);
  expect(spy).toHaveBeenCalledTimes(2);
  workers[1]!.become("installed");
  await vi.advanceTimersByTimeAsync(120_000);
  expect(spy).toHaveBeenCalledTimes(2);
});

test("a browser that forbids it is not asked again", async () => {
  const { spy, worker } = container(async () => {
    throw new DOMException("not allowed", "SecurityError");
  });
  await installOfflineWorker(worker);
  await vi.advanceTimersByTimeAsync(120_000);
  expect(spy).toHaveBeenCalledTimes(1);
});
