import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { getFile, getJson, Refused, sendJson } from "../api";
import { browserEnv } from "../places/env";
import { useSession } from "../stores/session";
import { type Job, useJob } from "./useJob";

export type Method = "ankiFile" | "ankiConnect" | "csvFile";

export interface Order {
  language: string;
  since: string;
  deck: string;
  method: Method;
}

export interface Export extends Job {
  words: number | null;
  /** Words that Anki had already. */
  skipped: number | null;
  /** Of the file. */
  name: string | null;
}

interface Answer {
  /** The last one, until the app has told of its end. */
  work: Export | null;
  /** This one was done, but `work` is a later one: another device was told of its end. */
  was_done?: Method;
}

const URL = "/api/export-words/";

/** An export goes on whatever screen is open: it may take long. */
export const useWordsExport = defineStore("words-export", () => {
  const session = useSession();
  const { busy, message, fields, run, follow } = useJob<Answer>({
    start: (id, body) => sendJson("POST", URL, { ...body, id }),
    ask: (id) => getJson(`${URL}?id=${encodeURIComponent(id)}`),
    jobOf: ({ work }) => work,
    finish: async ({ work }) => {
      if (!work?.name) return true;
      const file = await getFile(`${URL}${work.id}/file`).catch(nullIfGone);
      if (file) download(work.name, new Blob([file.data], { type: file.type }));
      return file !== null;
    },
    superseded: ({ was_done: method }) => {
      if (!method) return null;
      return method === "ankiConnect"
        ? "The words were exported to Anki: another device was told so."
        : "The words were exported: their file was taken on another device.";
    },
  });
  const done = ref("");
  /** The last one that the server had. */
  let last: string | undefined;

  function start(order: Order): Promise<boolean> {
    const id = browserEnv().newId();
    return toEnd(id, () => run(id, order, last));
  }

  /** One of which the reader was not told yet: the app was opened anew since. */
  function show(work: Export | null): void {
    if (busy.value || !work || work.id === last) return;
    void toEnd(work.id, () => follow(work.id));
  }

  async function toEnd(id: string, wait: () => Promise<Answer | null>): Promise<boolean> {
    if (busy.value) return false;
    done.value = "";
    const answer = await wait();
    last = id;
    // The server keeps the file until then, or for a limited time.
    session.request(() => sendJson("DELETE", URL + id)).catch(() => {});
    if (answer?.work?.id !== id) return false;
    done.value = doneText(answer.work);
    return true;
  }

  function forgetMessages(): void {
    if (busy.value) return;
    done.value = "";
    message.value = "";
    fields.value = {};
  }

  return { isRunning: computed(() => busy.value), message, fields, done, start, show, forgetMessages };
});

function doneText({ name, words, skipped }: Export): string {
  if (name) return `Exported ${wordsText(words ?? 0)} to ${name}.`;
  const text = "Successfully exported words to Anki.";
  if (!skipped) return text;
  return `${text} ${wordsText(skipped)} ${skipped === 1 ? "was" : "were"} skipped due to duplication.`;
}

/** The server was started anew since. */
function nullIfGone(err: unknown): null {
  if (err instanceof Refused && err.status === 404) return null;
  throw err;
}

export function wordsText(count: number): string {
  return `${count} ${count === 1 ? "word" : "words"}`;
}

function download(name: string, data: Blob): void {
  const link = document.createElement("a");
  link.href = globalThis.URL.createObjectURL(data);
  link.download = name;
  link.click();
  // Not at once: Safari starts the download later.
  setTimeout(() => globalThis.URL.revokeObjectURL(link.href), 60_000);
}
