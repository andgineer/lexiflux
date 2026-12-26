import { mayPass, Unreachable } from "../api";

/** The server as the parts of the reader see it. */
export interface Connection {
  /** Whether there was an answer the last time. */
  online(): boolean;
  /** Any answer of the server, also a refusal; fails with `Unreachable` without one. */
  send(url: string, init?: RequestInit): Promise<Response>;
  /** Settles when the connection is back, or when it is time to try again. */
  returned(signal: AbortSignal): Promise<void>;
}

/** Asks until the server answers. `onWait` is called each time it did not. */
export async function retryUnreachable<T>(
  connection: Connection,
  ask: () => Promise<T>,
  signal: AbortSignal,
  onWait: () => void = () => {},
): Promise<T> {
  for (;;) {
    try {
      return await ask();
    } catch (err) {
      if (!(err instanceof Unreachable)) throw err;
      signal.throwIfAborted();
      onWait();
      await connection.returned(signal);
    }
  }
}

/** Also a failing server is asked again. */
export function untilHad<T>(
  connection: Connection,
  ask: () => Promise<T>,
  signal: AbortSignal,
): Promise<T> {
  return retryUnreachable(
    connection,
    () =>
      ask().catch((err: unknown) => {
        throw mayPass(err) ? new Unreachable(String(err)) : err;
      }),
    signal,
  );
}

export function pause(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}
