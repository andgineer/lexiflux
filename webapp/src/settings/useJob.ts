import { mayPass, Refused, Unreachable } from "../api";
import { pause } from "../reader/connection";
import { useWork } from "./useWork";

export interface Job {
  id: string;
  state: "working" | "done" | "failed";
  error: string;
}

const ASK_EVERY_MS = 1_000;
const SUPERSEDED =
  "The connection was lost, and something newer was done from another device. This was not done.";

/**
 * Work that may take the server minutes: it only starts it, and the app asks for its end. The name
 * of the job makes starting it again harmless.
 */
export function useJob<S>({ start, ask, jobOf, finish, superseded }: {
  /** Tells of another job when that one is under way: then nothing was started. */
  start: (id: string, body: object) => Promise<S>;
  /** Of this job, or of the last one when the server does not know it. */
  ask: (id: string) => Promise<S>;
  jobOf: (state: S) => Job | null;
  /** Fetches what the job made; false when the server has it no more. */
  finish?: (state: S) => Promise<boolean>;
  /** What to say of this job when the server has a later one; without it, that it was not done. */
  superseded?: (state: S) => string | null;
}) {
  const { signal } = new AbortController();
  const work = useWork();

  /** What the server tells once nothing is under way; it may not know this job. */
  async function ended(id: string): Promise<S> {
    for (;;) {
      const state = await waitedOut(() => ask(id));
      const job = jobOf(state);
      if (job?.state === "failed" && job.id === id) throw new Refused(400, { error: job.error });
      const isOver =
        job?.state !== "working" &&
        (job?.id !== id || !finish || (await waitedOut(() => finish(state))));
      if (isOver) return state;
      await pause(ASK_EVERY_MS, signal);
    }
  }

  /**
   * Starts the job and waits for its end; null when it failed. It is started again only while the
   * server has seen neither it nor a later one: `earlier` is the last one from before.
   */
  function run(id: string, body: object, earlier?: string): Promise<S | null> {
    let isSent = false;
    return work.run(async () => {
      for (;;) {
        if (isSent) {
          const state = await ended(id);
          const last = jobOf(state)?.id;
          if (last === id) return state;
          if (last && last !== earlier) throw new Refused(409, { error: superseded?.(state) ?? SUPERSEDED });
        }
        isSent = true;
        // Another one when that is under way: this one has to wait for it.
        earlier = jobOf(await start(id, body))?.id;
      }
    });
  }

  /** Waits for a job that was started before. */
  function follow(id: string): Promise<S | null> {
    return work.run(() => ended(id));
  }

  return { ...work, run, follow };
}

/** A failing server is asked again, as one that does not answer. */
async function waitedOut<T>(ask: () => Promise<T>): Promise<T> {
  try {
    return await ask();
  } catch (err) {
    throw mayPass(err) ? new Unreachable(String(err)) : err;
  }
}
