export interface PlaceJson {
  page: number;
  word: number;
  scroll: number;
}

export interface Row extends PlaceJson {
  device: string;
  device_name: string;
  move: string;
  seq: number;
  history: PlaceJson[];
  current: number;
  readAt: number;
}

export interface Location {
  page: number;
  word: number;
  lastAccess: number;
}

export interface Request {
  method: string;
  url: string;
  headers: Record<string, string>;
  body?: string;
  session: number | null;
}

export interface Reply {
  status: number;
  body: Record<string, unknown>;
}

const failure = (status: number): Reply => ({ status, body: { error: String(status) } });

/** The transition table of lexiflux/views/place_views.py; place_cases.json is run against both. */
export class FakeServer {
  rows = new Map<string, Row[]>();
  locations = new Map<string, Location>();

  constructor(
    readonly books: string[],
    readonly now: () => number,
  ) {}

  key(user: number, book: string): string {
    return `${user}:${book}`;
  }

  rowsOf(user: number, book: string): Row[] {
    return this.rows.get(this.key(user, book)) ?? [];
  }

  handle(request: Request): Reply {
    const [, book, device] =
      /^\/api\/places\/([^/]+)(?:\/([0-9a-f-]{36}))?$/.exec(request.url) ?? [];
    if (!book) return failure(404);
    if (request.method !== (device ? "PUT" : "GET")) return failure(405);
    if (request.session === null) return failure(401);
    if (device) return this.#put(request, decodeURIComponent(book), device);
    return this.#get(request.session, decodeURIComponent(book));
  }

  #get(user: number, book: string): Reply {
    if (!this.books.includes(book)) return failure(404);
    return { status: 200, body: { user, book, places: this.#places(user, book) } };
  }

  #put(request: Request, book: string, device: string): Reply {
    if (request.headers["X-Lexiflux"] !== "1") return failure(403);
    if (request.headers["Content-Type"] !== "application/json") return failure(415);
    const body = JSON.parse(request.body ?? "null");
    const user = request.session as number;
    if (body.user !== user) return failure(409);
    if (!this.books.includes(book)) return failure(404);
    if (!isValid(body)) return failure(400);

    const rows = this.rowsOf(user, book);
    let row = rows.find((candidate) => candidate.device === device);
    if (!row || (body.seq > row.seq && body.known_moves.includes(row.move))) {
      row = {
        device,
        device_name: body.device_name,
        move: body.move,
        seq: body.seq,
        ...placeOf(body),
        history: body.history.map(placeOf),
        current: body.current,
        readAt: this.now() - Math.max(body.age_ms, 0),
      };
      const mine = row;
      const after = [...rows.filter((candidate) => candidate.device !== device), mine];
      this.rows.set(this.key(user, book), after);
      const latest = after.reduce((a, b) => (b.readAt > a.readAt ? b : a));
      this.locations.set(this.key(user, book), {
        page: latest.page,
        word: latest.word,
        lastAccess: Math.max(
          latest.readAt,
          this.now() - Math.max(body.opened_age_ms, 0),
          this.locations.get(this.key(user, book))?.lastAccess ?? 0,
        ),
      });
    }
    const { move, seq, history, current } = row;
    const stored = { move, seq, ...placeOf(row), history, current };
    return {
      status: 200,
      body: { user, book, device, ...stored, places: this.#places(user, book) },
    };
  }

  #places(user: number, book: string): Record<string, unknown>[] {
    const rows = [...this.rowsOf(user, book)].sort((a, b) => b.readAt - a.readAt);
    return rows.map(({ readAt, ...row }) => ({ ...row, age_ms: this.now() - readAt }));
  }
}

function placeOf({ page, word, scroll }: PlaceJson): PlaceJson {
  return { page, word, scroll };
}

function isValid(body: Record<string, unknown>): boolean {
  const integer = (value: unknown, low: number, high = 2 ** 31 - 1) =>
    Number.isInteger(value) && (value as number) >= low && (value as number) <= high;
  const place = (raw: unknown) => {
    const { page, word, scroll } = raw as Record<string, unknown>;
    return (
      integer(page, 1) &&
      integer(word, -1) &&
      typeof scroll === "number" &&
      scroll >= 0 &&
      scroll <= 1
    );
  };
  const { history, known_moves: known } = body;
  const id = (raw: unknown) => typeof raw === "string" && /^[0-9a-f-]{36}$/.test(raw);
  return (
    place(body) &&
    id(body.move) &&
    Array.isArray(known) &&
    known.length <= 100 &&
    known.every(id) &&
    integer(body.seq, 1, Number.MAX_SAFE_INTEGER) &&
    Array.isArray(history) &&
    history.length >= 1 &&
    history.length <= 100 &&
    history.every(place) &&
    integer(body.current, 0, history.length - 1) &&
    typeof body.age_ms === "number" &&
    typeof body.opened_age_ms === "number" &&
    typeof body.device_name === "string"
  );
}
