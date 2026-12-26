import { onScopeDispose, ref, shallowRef } from "vue";
import { getJson, Refused, SignedOut } from "../api";
import { retryUnreachable, untilHad } from "../reader/connection";
import { useConnection } from "../reader/useConnection";
import { useSession } from "../stores/session";
import { useSaveQueue } from "./saveQueue";

/**
 * Work that the server may be asked for twice. It is asked again until there is an answer, also
 * after the screen is left, and only one at a time.
 */
export function useWork() {
  const session = useSession();
  const connection = useConnection();
  const busy = ref(false);
  const message = ref("");
  const fields = ref<Record<string, string>>({});

  /** Null when it was refused, or when something is under way already. */
  async function run<T>(ask: () => Promise<T>): Promise<T | null> {
    if (busy.value) return null;
    busy.value = true;
    message.value = "";
    fields.value = {};
    try {
      const { signal } = new AbortController();
      return await retryUnreachable(connection, () => session.request(ask), signal);
    } catch (err) {
      if (err instanceof Refused) {
        fields.value = err.fault.fields ?? {};
        if (!Object.keys(fields.value).length)
          message.value = err.fault.error ?? `The server refused it (error ${err.status}).`;
      } else if (!(err instanceof SignedOut)) throw err;
      return null;
    } finally {
      busy.value = false;
    }
  }

  return { busy, message, fields, run };
}

/** What a screen shows; asked for once everything is saved, until the server gives it or the screen is left. */
export function useAnswer<T>(url: () => string) {
  const session = useSession();
  const connection = useConnection();
  const queue = useSaveQueue();
  const answer = shallowRef<T | null>(null);
  const refusal = ref("");
  const closing = new AbortController();
  let asked = 0;
  onScopeDispose(() => closing.abort());

  /** True when `answer` is new. */
  async function ask(): Promise<boolean> {
    const own = ++asked;
    await queue.empty();
    if (own !== asked || closing.signal.aborted) return false;
    try {
      const got = await untilHad(
        connection,
        () => session.request(() => getJson<T>(url())),
        closing.signal,
      );
      if (own !== asked) return false;
      refusal.value = "";
      answer.value = got;
      return true;
    } catch (err) {
      if (err instanceof Refused) {
        if (own === asked) refusal.value = err.fault.error ?? "This did not load.";
      } else if (!closing.signal.aborted && !(err instanceof SignedOut)) throw err;
      return false;
    }
  }

  /** What is on its way is older than what the reader did since. */
  function drop(): void {
    asked++;
  }

  return { answer, refusal, closing: closing.signal, ask, drop };
}
