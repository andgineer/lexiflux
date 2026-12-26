import { computed, onScopeDispose, ref, watch } from "vue";
import { csrfToken, mayPass, send, Unreachable } from "../api";
import type { Font } from "../books/reader";
import { Retry } from "../retry";
import { useSession } from "../stores/session";

const SERIF = "serif";

/** Shown with what the device has: the app loads no fonts. */
export const FONTS = [
  { name: "Serif", value: SERIF },
  {
    name: "System default",
    value:
      '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Oxygen-Sans, Ubuntu, Cantarell, "Helvetica Neue", sans-serif',
  },
  { name: "Sans-serif", value: "sans-serif" },
  { name: "Monospace", value: "monospace" },
  { name: "Roboto", value: '"Roboto", sans-serif' },
  { name: "Open Sans", value: '"Open Sans", sans-serif' },
  { name: "Noto Sans", value: '"Noto Sans", sans-serif' },
  { name: "Lato", value: '"Lato", sans-serif' },
];
export const MIN_SIZE = 12;
export const MAX_SIZE = 24;
const DEFAULT_SIZE = 19;

type SavedFont = { [name in keyof Font]: string };
type Changes = Record<string, SavedFont>;

/** The font of a book, kept on the device until the server has it. */
export function useReaderSettings(code: string) {
  const session = useSession();
  const key = `lexiflux-fonts:${session.boot?.user}`;
  const unsent = ref<Changes>(readChanges(key));
  const sendAgain = new Retry(() => sendAll());
  let sending = false;
  let closed = false;

  const saved = computed<Font | undefined>(() => {
    const settings = session.boot?.reader_settings;
    return unsent.value[code] ?? settings?.books[code] ?? settings?.default;
  });
  const size = computed(() => {
    const px = Math.round(parseFloat(saved.value?.font_size ?? ""));
    return px ? Math.min(Math.max(px, MIN_SIZE), MAX_SIZE) : DEFAULT_SIZE;
  });
  const family = computed(() => saved.value?.font_family ?? SERIF);
  const style = computed(() => ({
    fontSize: `${size.value}px`,
    fontFamily: family.value === SERIF ? "var(--serif)" : family.value,
  }));

  function change(font: { size?: number; family?: string }): void {
    const px = Math.min(Math.max(font.size ?? size.value, MIN_SIZE), MAX_SIZE);
    const next = { font_size: `${px}px`, font_family: font.family ?? family.value };
    store({ ...unsent.value, [code]: next });
    void sendAll();
  }

  function store(changes: Changes): void {
    unsent.value = changes;
    try {
      localStorage.setItem(key, JSON.stringify(changes));
    } catch {
      // Then it lasts until the app is closed.
    }
  }

  async function sendAll(): Promise<void> {
    if (sending) return;
    sending = true;
    try {
      for (let next = Object.entries(unsent.value)[0]; next; ) {
        const [book, font] = next;
        const body = new URLSearchParams({ book_code: book, ...font });
        const response = await session.request(() =>
          send("/api/reader-settings/", {
            method: "POST",
            headers: { "X-CSRFToken": csrfToken() },
            body,
          }),
        );
        if (response.status >= 500) throw new Unreachable("the settings were not saved");
        // The server's settings are asked for before the device forgets its own.
        await session.askBoot();
        const { [book]: latest, ...others } = unsent.value;
        if (latest === font) store(others);
        next = Object.entries(unsent.value)[0];
      }
      sendAgain.succeeded();
    } catch (err) {
      if (mayPass(err) && !closed) sendAgain.later();
    } finally {
      sending = false;
    }
  }

  watch(
    () => session.online,
    (online) => online && void sendAll(),
    { immediate: true },
  );

  // What is left is sent when a book is opened: the next reader may know a newer font.
  onScopeDispose(() => {
    closed = true;
    sendAgain.stop();
  });

  return { size, family, style, change };
}

function readChanges(key: string): Changes {
  try {
    const changes: unknown = JSON.parse(localStorage.getItem(key) ?? "{}");
    return changes && typeof changes === "object" ? (changes as Changes) : {};
  } catch {
    return {};
  }
}
