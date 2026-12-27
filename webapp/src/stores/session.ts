import { defineStore } from "pinia";
import { ref, shallowRef } from "vue";
import {
  getJson,
  loginUrl,
  mayPass,
  signOutOfServer,
  Refused,
  SignedOut,
  Unreachable,
} from "../api";
import { Books } from "../books/books";
import { BooksDb } from "../books/db";
import { type Boot, forgetReader, knownReader, rememberReader } from "../books/reader";
import { deviceName, syncTag } from "../places/background";
import { Places } from "../places/place";
import { Retry } from "../retry";

const ASK_AGAIN_MS = 15_000;

/** Whose data is on the screen, and whether the server can be reached. */
export const useSession = defineStore("session", () => {
  /** Null until it is known who is reading. */
  const boot = shallowRef<Boot | null>(null);
  const online = ref(navigator.onLine);
  /** The browser cannot store the reading place. */
  const cannotSavePlace = ref(false);
  /** Grows with every change of the books and places on the device. */
  const changes = ref(0);
  /** Codes of the books that had no room on the device. */
  const noRoom = ref(new Set<string>());

  const bootAgain = new Retry(() => askBoot());
  const db = new BooksDb();
  let books: Books | null = null;
  let places: Places | null = null;
  let losses = 0;

  function open(reader: Boot): void {
    boot.value = reader;
    if (books) return;
    const userId = reader.user;
    books = new Books({
      db,
      userId,
      onChange: () => changes.value++,
      onNoSpace: (code) => noRoom.value.add(code),
      request,
    });
    places = new Places({
      userId,
      deviceName: deviceName(),
      onChange: (code) => {
        if (isHidden() && places?.isUnsent(code)) sendAfterClosing(userId);
        changes.value++;
      },
      onCannotSave: () => {
        cannotSavePlace.value = true;
      },
      makingRoom: (write) => (books as Books).makingRoom(write),
    });
    places.start();
    document.addEventListener("visibilitychange", async () => {
      if (!isHidden()) return;
      const own = [...(await (places as Places).ownPlaces()).values()];
      if (isHidden() && own.some(({ seq, ackedSeq }) => seq > ackedSeq)) sendAfterClosing(userId);
    });
  }

  /**
   * Where the browser can, it sends the places after the app is closed. Not asked for while the
   * app is on the screen: with a connection the browser would send at once what the app is sending.
   */
  function sendAfterClosing(userId: number): void {
    void navigator.serviceWorker?.ready
      .then((registration) => (registration as SyncRegistration).sync?.register(syncTag(userId)))
      .catch(() => {});
  }

  /** Settles once it is known who is reading, or that this cannot be known now. */
  async function start(): Promise<void> {
    const known = await knownReader(db).catch(() => null);
    if (known) open(known);
    addEventListener("offline", () => {
      losses++;
      online.value = false;
    });
    addEventListener("online", () => void askBoot());
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && !online.value) void askBoot();
    });
    setInterval(() => {
      if (!online.value) void askBoot();
    }, ASK_AGAIN_MS);
    const asked = askBoot();
    if (!known) await asked;
  }

  async function askBoot(): Promise<void> {
    const answer = await request(() => getJson<Boot>("/api/boot")).catch((err: unknown) => {
      if (mayPass(err)) bootAgain.later();
      return null;
    });
    if (typeof answer?.user !== "number") return;
    bootAgain.succeeded();
    const another = boot.value !== null && boot.value.user !== answer.user;
    if (!another) open(answer);
    const remember = () => rememberReader(db, answer);
    await (another ? remember() : (books as Books).makingRoom(remember)).catch(() => {});
    if (another) location.reload();
  }

  /** Every request to the server goes through here: it shows whether there is a connection. */
  async function request<T>(ask: () => Promise<T>): Promise<T> {
    const before = losses;
    // An answer from before the connection was lost says nothing about now.
    const answered = () => {
      if (losses === before) online.value = true;
    };
    try {
      const answer = await ask();
      answered();
      return answer;
    } catch (err) {
      if (err instanceof SignedOut) signIn();
      else if (err instanceof Unreachable) online.value = false;
      else if (err instanceof Refused) answered();
      throw err;
    }
  }

  /** Everything on the device stays. */
  function signIn(): void {
    location.assign(loginUrl(location.pathname + location.search));
  }

  /** The books leave the device, the reading places stay and are sent when this reader is back. */
  async function signOut(): Promise<void> {
    await Promise.race([places?.sendAll(), new Promise((resolve) => setTimeout(resolve, 3_000))]);
    await request(signOutOfServer);
    await forgetReader(db);
    await books?.clear();
    location.assign(loginUrl("/"));
  }

  return {
    boot,
    online,
    cannotSavePlace,
    changes,
    noRoom,
    start,
    askBoot,
    request,
    signOut,
    /** Of the reader in `boot`; only after `start`, and only with one. */
    books: () => books as Books,
    places: () => places as Places,
  };
});

function isHidden(): boolean {
  return document.visibilityState === "hidden";
}

interface SyncRegistration extends ServiceWorkerRegistration {
  sync?: { register(tag: string): Promise<void> };
}
