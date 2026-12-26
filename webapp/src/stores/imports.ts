import { defineStore } from "pinia";
import { reactive, ref, shallowRef, watch } from "vue";
import { type Fault, getJson, postFiles, Refused, SignedOut } from "../api";
import { Draft } from "../draft";
import { browserEnv } from "../places/env";
import { pause, retryUnreachable, untilHad } from "../reader/connection";
import { useConnection } from "../reader/useConnection";
import { useLibrary } from "./library";
import { useSession } from "./session";
import { type Running, StartedImports } from "./startedImports";

const ASK_EVERY_MS = 1_000;
/** Straight after a reload the import itself may still be on its way to the server. */
const ASK_FOR_UNKNOWN = 5;
const UPLOAD_TIMEOUT_MS = 600_000;

interface ImportState extends Fault {
  state: "working" | "ready" | "failed";
  book: number | null;
}

interface Typed {
  /** An address or the text itself. */
  text: string;
  cleaning: string;
  format: string;
}

const EMPTY: Typed = { text: "", cleaning: "moderate", format: "txt" };

/** The import that the server is doing, whatever screen is open. */
export const useImports = defineStore("imports", () => {
  const session = useSession();
  const library = useLibrary();
  const connection = useConnection();
  const user = session.boot?.user;
  const draft = new Draft<Typed>(user, "add");
  const unfinished = new StartedImports(user);

  const typed = reactive<Typed>({ ...EMPTY, ...draft.read() });
  const file = shallowRef<File | null>(null);
  const running = ref<Running | null>(null);
  /** The form of this tab started what `running`, `added` or `failure` tells of. */
  const isOwn = ref(true);
  /** By the title of the book, or as `Running` when the library did not load. */
  const added = ref<{ name: string; book: number } | null>(null);
  const failure = ref<({ name: string } & Fault) | null>(null);

  watch(typed, () => draft.keep(typed));

  async function add(): Promise<void> {
    dismiss();
    const text = typed.text.trim();
    const name = file.value?.name ?? (isLink(text) ? text : "The pasted text");
    const fields = new FormData();
    if (file.value) {
      let content: ArrayBuffer;
      try {
        // Once and at the start: a file changed on the disk later looks like a lost connection.
        content = await file.value.arrayBuffer();
      } catch {
        const error = "The file cannot be read. Choose it again.";
        failure.value = { name, error, fields: { file: error } };
        return;
      }
      fields.set("importType", "file");
      fields.set("file", new File([content], name));
    } else if (isLink(text)) {
      fields.set("importType", "url");
      fields.set("url", text);
      fields.set("cleaning_level", typed.cleaning);
    } else {
      fields.set("importType", "paste");
      fields.set("pasted_content", new File([typed.text], "pasted"));
      fields.set("paste_format", typed.format);
    }
    await follow({ id: browserEnv().newId(), name }, true, fields);
  }

  /** Goes on waiting for an import that was started before the app was closed. */
  function resume(): void {
    if (running.value) return;
    const own = unfinished.own();
    const last = own ?? unfinished.shared();
    if (last) void follow(last, own !== null);
  }

  /** To the end of the import. The id makes sending the same `fields` again harmless. */
  async function follow(it: Running, own: boolean, fields: FormData | null = null): Promise<void> {
    running.value = it;
    isOwn.value = own;
    fields?.set("id", it.id);
    const { signal } = new AbortController();
    /** The server may have it: it answered, or its answer may have been lost. */
    let isThere = !fields;
    const post = (form: FormData) =>
      session.request(() => postFiles<ImportState>("/api/import-book/", form, UPLOAD_TIMEOUT_MS));
    const send = async (form: FormData) => {
      const answer = await retryUnreachable(connection, () => post(form), signal, () => {
        isThere = true;
      });
      isThere = true;
      unfinished.share(it);
      return answer;
    };
    const ask = () => session.request(() => getJson<ImportState>(`/api/import-book/${it.id}`));

    let signedOut = false;
    let unknown = 0;
    if (own) unfinished.start(it);
    try {
      let now: ImportState | null = fields && (await send(fields));
      while (now === null || now.state === "working") {
        if (now || unknown) await pause(ASK_EVERY_MS, signal);
        try {
          now = await untilHad(connection, ask, signal);
        } catch (err) {
          if (!(err instanceof Refused && err.status === 404)) throw err;
          // The server was started anew before the end, or never got it.
          if (fields) now = await send(fields);
          // Its own tab may be sending it again.
          else if (!own) return;
          else if (++unknown === ASK_FOR_UNKNOWN)
            throw new Refused(404, { error: "The server did not finish it. Add it again." });
        }
      }
      if (now.book === null) {
        failure.value = { name: it.name, error: now.error, fields: now.fields };
      } else {
        // A first book in its language brings the settings of that language.
        const [isListed] = await Promise.all([library.askList(), session.askBoot()]);
        if (own) resetForm();
        const title = library.books?.find(({ id }) => id === now.book)?.title;
        // Not in the list: deleted already.
        if (title || !isListed) added.value = { name: title ?? it.name, book: now.book };
      }
    } catch (err) {
      signedOut = err instanceof SignedOut;
      if (err instanceof Refused) {
        const error = err.fault.error ?? `The server refused it (error ${err.status}).`;
        failure.value = { name: it.name, error, fields: err.fault.fields };
      } else if (!signedOut) throw err;
    } finally {
      if (!(signedOut && isThere)) unfinished.end(it);
      running.value = null;
    }
  }

  function resetForm(): void {
    Object.assign(typed, EMPTY);
    file.value = null;
  }

  function dismiss(): void {
    added.value = null;
    failure.value = null;
  }

  return { typed, file, running, isOwn, added, failure, add, resume, resetForm, dismiss };
});

export function isLink(text: string): boolean {
  return /^https?:\/\/\S+$/i.test(text.trim());
}
