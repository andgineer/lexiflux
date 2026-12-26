// An NDJSON response body whose chunks the test delivers one at a time.
export class ControlledStream {
  /** Of the settings that the server took. */
  version: string | null = null;
  private encoder = new TextEncoder();
  private queue: ({ done: boolean; value?: Uint8Array } | Error)[] = [];
  private waiting: ((result: { done: boolean; value?: Uint8Array }) => void) | null = null;
  private failWith: ((error: Error) => void) | null = null;

  // As much of a response as the reader uses.
  get response(): Response {
    const headers = { get: () => this.version };
    const body = { getReader: () => this.reader };
    return { ok: true, status: 200, headers, body } as unknown as Response;
  }

  reader = {
    read: (): Promise<{ done: boolean; value?: Uint8Array }> => {
      const next = this.queue.shift();
      if (next instanceof Error) return Promise.reject(next);
      if (next) return Promise.resolve(next);
      return new Promise((resolve, reject) => {
        this.waiting = resolve;
        this.failWith = reject;
      });
    },
  };

  send(...events: object[]): void {
    for (const event of events) {
      this.deliver({ done: false, value: this.encoder.encode(JSON.stringify(event) + '\n') });
    }
  }

  end(): void {
    this.deliver({ done: true });
  }

  fail(error: Error): void {
    const reject = this.failWith;
    if (!reject) {
      this.queue.push(error);
      return;
    }
    this.waiting = null;
    this.failWith = null;
    reject(error);
  }

  private deliver(result: { done: boolean; value?: Uint8Array }): void {
    if (this.waiting) {
      const resolve = this.waiting;
      this.waiting = null;
      this.failWith = null;
      resolve(result);
    } else {
      this.queue.push(result);
    }
  }
}
