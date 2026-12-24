export interface Place {
  page: number;
  /** The first word on screen, -1 on a page without words. */
  word: number;
  /** 0-1, used only on a page without words. */
  scroll: number;
}

export interface History {
  history: Place[];
  current: number;
}

export interface Numbered extends Place, History {
  /** The move's own random id; a renumbered move gets another one. */
  moveId: string;
  seq: number;
}

export interface PlaceRecord extends Numbered {
  v: 1;
  userId: number;
  bookCode: string;
  /** Another one than in other books once an old copy of this device was found here. */
  deviceId: string;
  /** This move and those it comes after: the acknowledged one first, then the latest first. */
  knownMoves: string[];
  movedAt: number;
  openedAt: number;
  ackedSeq: number;
}

export interface DevicePlace extends Numbered {
  device: string;
  deviceName: string;
  /** By this device's clock, and never too late: a slow answer must not make a place look newer. */
  readAt: number;
}

export const MAX_HISTORY = 100;
const MAX_KNOWN_MOVES = 100;
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
export const NO_HISTORY: History = { history: [], current: -1 };

type Fields = Record<string, unknown>;

function isInteger(value: unknown, low: number): value is number {
  return Number.isSafeInteger(value) && (value as number) >= low;
}

export function isId(value: unknown): value is string {
  return typeof value === "string" && UUID.test(value);
}

export function parsePlace(raw: unknown): Place | null {
  const { page, word, scroll } = (raw ?? {}) as Fields;
  if (!isInteger(page, 1) || !isInteger(word, -1)) return null;
  if (typeof scroll !== "number" || !(scroll >= 0 && scroll <= 1)) return null;
  return { page, word, scroll };
}

function parseNumbered(raw: unknown, moveId: unknown): Numbered | null {
  const place = parsePlace(raw);
  const { seq, history, current } = (raw ?? {}) as Fields;
  if (!place || !isId(moveId) || !isInteger(seq, 1) || !Array.isArray(history)) return null;
  const places = history.map(parsePlace);
  if (!isInteger(current, 0) || current >= places.length || places.includes(null)) return null;
  return { moveId, seq, ...place, history: places as Place[], current };
}

/** Null for anything that is not this book's record: an unreadable copy counts as absent. */
export function parseRecord(raw: unknown, userId: number, bookCode: string): PlaceRecord | null {
  const { moveId, deviceId, knownMoves, movedAt, openedAt, ackedSeq, ...rest } = (raw ??
    {}) as Fields;
  const numbered = parseNumbered(raw, moveId);
  if (!numbered || rest.userId !== userId || rest.bookCode !== bookCode) return null;
  if (!isId(deviceId) || !isInteger(ackedSeq, 0)) return null;
  if (!Array.isArray(knownMoves) || !knownMoves.every(isId)) return null;
  if (!Number.isFinite(movedAt) || !Number.isFinite(openedAt)) return null;
  return {
    v: 1,
    userId,
    bookCode,
    deviceId,
    knownMoves,
    ...numbered,
    movedAt: movedAt as number,
    openedAt: openedAt as number,
    ackedSeq,
  };
}

export function parseDevicePlace(raw: unknown, askedAt: number): DevicePlace | null {
  const { move, device, device_name: deviceName, age_ms: age } = (raw ?? {}) as Fields;
  const numbered = parseNumbered(raw, move);
  if (!numbered || typeof device !== "string" || !Number.isFinite(age)) return null;
  return {
    ...numbered,
    device,
    deviceName: typeof deviceName === "string" ? deviceName : "",
    readAt: askedAt - (age as number),
  };
}

export function placeOf({ page, word, scroll }: Place): Place {
  return { page, word, scroll };
}

/** Keeps the first, acknowledged move, then the latest ones, the latest first. */
export function remember(moves: string[], ...latest: string[]): string[] {
  const all = [...moves.slice(0, 1), ...latest, ...moves.slice(1)];
  return [...new Set(all)].slice(0, MAX_KNOWN_MOVES);
}

export function isUnsent(record: PlaceRecord): boolean {
  return record.seq > record.ackedSeq;
}

/** The place on screen becomes the current entry. */
export function stay({ history, current }: History, here: Place): History {
  if (current < 0) return { history: [here], current: 0 };
  return { history: history.map((entry, i) => (i === current ? here : entry)), current };
}

/** Drops the entries after the current one and adds the target. */
export function append({ history, current }: History, target: Place): History {
  const kept = [...history.slice(0, current + 1), target].slice(-MAX_HISTORY);
  return { history: kept, current: kept.length - 1 };
}
