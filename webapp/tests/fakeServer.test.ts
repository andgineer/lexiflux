import { expect, it } from "vitest";
import cases from "../../tests/resources/place_cases.json";
import { FakeServer, type Row } from "./support/fakeServer";

const NOW = 1_800_000_000_000;
const BOOK = "some-book-code";
const USERS: Record<string, number> = { reader: 1, other: 2 };

type Stored = Omit<Row, "readAt"> & { age_ms: number };
interface Case {
  name: string;
  stored: Stored[];
  request: {
    device: string;
    body: Record<string, unknown> & { user: string };
    session?: string | null;
    headers?: Record<string, string>;
    book?: string;
  };
  status: number;
  expected_stored: Stored[];
  expected_location?: { page: number; word: number; last_access_age_ms: number } | null;
  answer?: Record<string, unknown>;
}

it.each(cases as unknown as Case[])("$name", (example) => {
  const server = new FakeServer([BOOK], () => NOW);
  const key = server.key(USERS.reader, BOOK);
  server.rows.set(
    key,
    example.stored.map(({ age_ms, ...row }) => ({ ...row, readAt: NOW - age_ms })),
  );
  const { device, body, session = "reader", headers, book = BOOK } = example.request;
  const reply = server.handle({
    method: "PUT",
    url: `/api/places/${book}/${device}`,
    headers: headers ?? { "Content-Type": "application/json", "X-Lexiflux": "1" },
    body: JSON.stringify({ ...body, user: USERS[body.user] }),
    session: session ? USERS[session] : null,
  });

  expect(reply.status).toBe(example.status);
  if (example.answer) expect(reply.body).toEqual({ ...example.answer, user: USERS.reader });
  else expect(reply.body).toHaveProperty("error");
  const byDevice = (rows: { device: string }[]) =>
    [...rows].sort((a, b) => a.device.localeCompare(b.device));
  const after = server
    .rowsOf(USERS.reader, BOOK)
    .map(({ readAt, ...row }) => ({ ...row, age_ms: NOW - readAt }));
  expect(byDevice(after)).toEqual(byDevice(example.expected_stored));
  const location = server.locations.get(key);
  expect(
    location
      ? { page: location.page, word: location.word, last_access_age_ms: NOW - location.lastAccess }
      : null,
  ).toEqual(example.expected_location ?? null);
});
