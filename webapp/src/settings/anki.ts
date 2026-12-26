import { defineStore } from "pinia";
import { ref, shallowRef } from "vue";
import { getJson, sendJson } from "../api";
import { browserEnv } from "../places/env";
import { type Job, useJob } from "./useJob";

type Kind = "connect" | "disconnect" | "take-copy";

export interface AnkiState {
  /** Null when there is no AnkiWeb account. */
  login: string | null;
  /** Not the server's login. */
  own: boolean;
  /** Null also while `work` is under way. */
  sync: {
    state: "open" | "preparing" | "error";
    error: string | null;
    write_error: string | null;
    last: {
      at: string | null;
      result: string | null;
      error: string | null;
      waiting: boolean;
      one_way: boolean;
      newer_on_ankiweb: boolean;
    } | null;
  } | null;
  languages: { code: string; name: string; instant: boolean; deck: string }[];
  work: (Job & { kind: Kind; warning: string | null }) | null;
}

const URL = "/api/anki";
const DONE: Record<Kind, string> = {
  connect: "Connected to AnkiWeb.",
  disconnect: "Disconnected from AnkiWeb.",
  "take-copy": "Lexiflux has AnkiWeb’s copy of your collection.",
};

/** AnkiWeb may take minutes, so its work goes on whatever screen is open. */
export const useAnki = defineStore("anki", () => {
  const kind = ref<Kind | null>(null);
  const state = shallowRef<AnkiState | null>(null);
  const done = ref("");
  const warning = ref("");
  const { busy, message: problem, run, follow } = useJob<AnkiState>({
    start: (id, body) => sendJson("POST", `${URL}/${kind.value}`, { ...body, id }),
    ask: () => getJson(URL),
    jobOf: ({ work }) => work,
  });

  /**
   * `body` may hold a password: it is kept nowhere but in this attempt. With `known` the job was
   * started before.
   */
  async function start(what: Kind, body = {}, known?: string): Promise<boolean> {
    if (busy.value) return false;
    kind.value = what;
    done.value = "";
    warning.value = "";
    const answer = await (known
      ? follow(known)
      : run(browserEnv().newId(), body, state.value?.work?.id));
    kind.value = null;
    if (!answer) return false;
    state.value = answer;
    warning.value = answer.work?.warning ?? "";
    if (!(what === "disconnect" && warning.value) && answer.work?.kind === what) done.value = DONE[what];
    return true;
  }

  /** What the server has; work that it is doing already is waited for. */
  function show(answer: AnkiState): void {
    if (busy.value) return;
    state.value = answer;
    const { work } = answer;
    if (work?.state === "working") void start(work.kind, {}, work.id);
  }

  function forgetMessages(): void {
    if (busy.value) return;
    done.value = "";
    warning.value = "";
    problem.value = "";
  }

  return { state, kind, done, warning, problem, start, show, forgetMessages };
});
