import { defineStore } from "pinia";
import { shallowRef } from "vue";
import { getJson, mayPass, Refused, SignedOut } from "../api";
import { Retry } from "../retry";
import { useSession } from "../stores/session";
import { useSaveQueue } from "./saveQueue";

interface Overview {
  /** Those that have settings, by name. */
  languages: { code: string; name: string; user_language: string | null; articles: number }[];
  all_languages: { code: string; name: string }[];
  last_language: string;
  keys: { set: number; total: number };
}

/** What the menu of the settings says about each of them. */
export const useOverview = defineStore("settings-overview", () => {
  const session = useSession();
  const queue = useSaveQueue();
  const overview = shallowRef<Overview | null>(null);
  const again = new Retry(() => ask());

  async function ask(): Promise<void> {
    await queue.empty();
    try {
      overview.value = await session.request(() => getJson<Overview>("/api/settings"));
      again.succeeded();
    } catch (err) {
      if (mayPass(err)) again.later();
      else if (!(err instanceof SignedOut || err instanceof Refused)) throw err;
    }
  }

  return { overview, ask, stop: () => again.stop() };
});
