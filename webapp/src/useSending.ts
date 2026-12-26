import { nextTick, ref } from "vue";
import { Refused, SignedOut, Unreachable } from "./api";
import { useSession } from "./stores/session";

/** One form's requests: what is under way and what the server says is wrong. */
export function useSending() {
  const session = useSession();
  const busy = ref(false);
  const message = ref("");
  const fields = ref<Record<string, string>>({});

  /** True when the server did it. */
  async function send(work: () => Promise<unknown>): Promise<boolean> {
    busy.value = true;
    message.value = "";
    fields.value = {};
    try {
      await session.request(work);
      return true;
    } catch (err) {
      if (err instanceof Refused) {
        fields.value = err.fault.fields ?? {};
        if (!Object.keys(fields.value).length)
          message.value = err.fault.error ?? `The server refused it (error ${err.status}).`;
        void focusOnError();
      } else if (err instanceof Unreachable) {
        message.value = "No answer from the server, so the change may not be saved. What you entered is still here.";
      } else if (!(err instanceof SignedOut)) throw err;
      return false;
    } finally {
      busy.value = false;
    }
  }

  return { busy, message, fields, send };
}

export async function focusOnError(): Promise<void> {
  await nextTick();
  document.querySelector<HTMLElement>("[aria-invalid]")?.focus();
}
