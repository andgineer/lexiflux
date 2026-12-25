import { type Connection, pause, retryUnreachable } from "./connection";

// A recording that fails at once still answers 503, so the retries must not hammer the server.
export const PRONOUNCE_RETRY_MS = 1000;

const PLAY_ICON =
  '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M11 5 6 9H3v6h3l5 4V5Z"/><path d="M15.5 9a4 4 0 0 1 0 6M18.5 6a8 8 0 0 1 0 12"/></svg>';
const PLAY_SPINNER = '<span class="spinner" aria-hidden="true"></span>';

/** The recordings of the words in the popups: one sound at a time. */
export class Pronunciation {
  readonly #connection: Connection;
  readonly #onChange: () => void;
  #audio: HTMLAudioElement | null = null;
  #wait: { button: HTMLButtonElement; controller: AbortController } | null = null;
  #revokeLater: string | null = null;

  /** `onChange`: a wait for a recording began or ended. */
  constructor(connection: Connection, onChange: () => void) {
    this.#connection = connection;
    this.#onChange = onChange;
  }

  isWaiting(button: HTMLButtonElement | null): boolean {
    return button !== null && this.#wait?.button === button;
  }

  createButton(params: URLSearchParams): HTMLButtonElement {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "pronounce-button";
    button.setAttribute("aria-label", "Play recording");
    button.innerHTML = PLAY_ICON;
    // The text hides the popup on this event.
    button.addEventListener("mouseup", (event) => event.stopPropagation());
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      void this.#pressed(button, params);
    });
    return button;
  }

  /** Before the popups inside go away. */
  release(root: HTMLElement): void {
    for (const button of root.querySelectorAll<HTMLButtonElement>(".pronounce-button")) {
      if (this.isWaiting(button)) this.#stopWait();
      const url = button.dataset.audioUrl;
      if (!url) continue;
      delete button.dataset.audioUrl;
      const audio = this.#audio;
      if (audio && audio.src === url && !audio.paused && !audio.ended) this.#revokeLater = url;
      else URL.revokeObjectURL(url);
    }
  }

  async #pressed(button: HTMLButtonElement, params: URLSearchParams): Promise<void> {
    this.#unlock();
    // A tap on the waiting button keeps its wait, which plays on arrival as the latest press.
    if (this.isWaiting(button)) return;
    this.#stopWait();
    const known = button.dataset.audioUrl;
    if (known) return this.#play(known);
    const wait = { button, controller: new AbortController() };
    const { signal } = wait.controller;
    this.#wait = wait;
    button.innerHTML = PLAY_SPINNER;
    this.#onChange();
    try {
      const blob = await this.#record(`/pronounce?${params}`, signal);
      if (!blob || signal.aborted || !button.isConnected) return;
      const url = URL.createObjectURL(blob);
      button.dataset.audioUrl = url;
      this.#play(url);
    } catch (error) {
      if (!signal.aborted) console.error("Error fetching pronunciation:", error);
    } finally {
      if (this.#wait === wait) this.#endWait();
    }
  }

  async #record(url: string, signal: AbortSignal): Promise<Blob | null> {
    for (;;) {
      const response = await retryUnreachable(
        this.#connection,
        () => this.#connection.send(url, { signal }),
        signal,
      );
      if (response.status === 503) {
        // The server keeps recording an abandoned word, so its next press is fast.
        await pause(PRONOUNCE_RETRY_MS, signal);
        continue;
      }
      return response.ok ? response.blob() : null;
    }
  }

  #stopWait(): void {
    if (!this.#wait) return;
    this.#wait.controller.abort();
    this.#endWait();
  }

  #endWait(): void {
    if (this.#wait) this.#wait.button.innerHTML = PLAY_ICON;
    this.#wait = null;
    this.#onChange();
  }

  #player(): HTMLAudioElement {
    if (!this.#audio) {
      this.#audio = new Audio();
      this.#audio.addEventListener("ended", () => this.#revokePending());
    }
    return this.#audio;
  }

  // iOS Safari only lets a later play() (after the fetch) through if the element played within the tap.
  #unlock(): void {
    const audio = this.#player();
    if (!audio.getAttribute("src")) audio.play().catch(() => undefined);
  }

  #play(url: string): void {
    const audio = this.#player();
    audio.pause();
    audio.src = url;
    this.#revokePending();
    audio.currentTime = 0;
    audio.play().catch((error) => {
      // A quick next press interrupts the starting play(), which the browser rejects with AbortError.
      if (error?.name !== "AbortError") console.error("Error playing pronunciation:", error);
    });
  }

  #revokePending(): void {
    if (this.#revokeLater) URL.revokeObjectURL(this.#revokeLater);
    this.#revokeLater = null;
  }
}
