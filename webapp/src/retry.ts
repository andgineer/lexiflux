import { RETRY_MS } from "./places/place";

/** Does the work again later, each time after a longer pause. */
export class Retry {
  readonly #work: () => Promise<unknown>;
  #failures = 0;
  #timer: ReturnType<typeof setTimeout> | undefined;

  constructor(work: () => Promise<unknown>) {
    this.#work = work;
  }

  later(): void {
    this.stop();
    this.#timer = setTimeout(
      () => void this.#work(),
      RETRY_MS[Math.min(this.#failures++, RETRY_MS.length - 1)],
    );
  }

  stop(): void {
    clearTimeout(this.#timer);
  }

  succeeded(): void {
    this.stop();
    this.#failures = 0;
  }
}
