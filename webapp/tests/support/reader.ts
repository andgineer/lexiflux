import type { DevicePlace, Opening, Place, Places } from "../../src/places/place";
import type { FakeServer, Row } from "./fakeServer";
import { BOOKS, type Device, type Fate, Tab, World } from "./world";

export type Settle = 0 | 1 | 2 | "all";

export type Event =
  | { do: "move" | "jump" | "back" | "forward"; device: number; tab: number; then: Settle }
  | { do: "scrollByCode"; device: number; tab: number }
  | { do: "openTab"; device: number }
  | { do: "openBook"; device: number; tab: number; book: number }
  | { do: "closeTab"; device: number; tab: number }
  | { do: "kill"; device: number; survives: "both" | "indexedDB" | "localStorage"; stale: number }
  | { do: "offline" | "online" | "networkBack"; device: number }
  | { do: "fate"; device: number; of: "PUT" | "GET"; fate: Fate }
  | { do: "session"; device: number; user: number | null }
  | { do: "clock"; device: number; by: number }
  | { do: "visible"; device: number; tab: number }
  | { do: "disconnect"; device: number; tab: number }
  | { do: "backup" | "restore" | "clone" | "localStorageFull" | "localStorageFree"; device: number }
  | { do: "recreateServer" | "saveServer" | "restoreServer" }
  | { do: "wait"; ms: number };

/** What the reader did, told without looking at anything place.ts keeps. */
interface Move {
  user: number;
  book: string;
  at: number;
  here: Place;
  behind: Place[];
  ahead: Place[];
  tab: Tab;
  /** The device's last move before this one: any of them after a loss. */
  after: Move[];
  reachedServer: boolean;
}

interface Step {
  /** What the device may hold: several after a loss that nothing could prevent, null for nothing. */
  options: (Move | null)[];
  stored: boolean;
  /** localStorage took it at once. */
  copied: boolean;
}

type Store = "indexedDB" | "localStorage";

/** One user's book on one device. */
interface Reading {
  device: Device;
  user: number;
  book: string;
  steps: Step[];
  /** The copy left by a kill, until the book is opened again. */
  onlyIn: Store | null;
}

interface Screen {
  book: string;
  behind: Place[];
  here: Place | null;
  ahead: Place[];
}

interface Backup {
  storage: Map<string, string>;
  disk: Device["disk"];
  readings: Pick<Reading, "user" | "book" | "steps" | "onlyIn">[];
}

interface Probe {
  reading: Reading;
  options: (Move | null)[];
  storage: Map<string, string>;
  disk: Device["disk"];
  after: string;
}

/** A place later than the opened one that the server had when the book was opened. */
interface Unoffered {
  tab: Tab;
  newer: Row;
  at: number;
  losses: number;
}

export class Violation extends Error {}

function demand(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Violation(message);
}

const text = (value: unknown) => JSON.stringify(value);
const heres = (moves: (Move | null)[]) => text(moves.map((move) => move && move.here));
const isMove = (move: Move | null): move is Move => move !== null;
const aroundOf = ({ behind, ahead }: Move) => text([behind.at(-1) ?? null, ahead[0] ?? null]);

export class Reader {
  readonly world = new World();
  readonly #screens = new Map<Tab, Screen>();
  /** The offer of an earlier opening is off. */
  readonly #openings = new Map<Tab, object>();
  readonly #readings: Reading[] = [];
  readonly #moves: Move[] = [];
  readonly #probes: Probe[] = [];
  readonly #backups = new Map<Device, Backup>();
  readonly #lastProbe = new Map<Reading, string>();
  readonly #lastUser = new Map<Device, number>();
  /** Devices that lost a move, were restored or cloned: the server may know more than they do. */
  readonly #oldCopies = new Set<Device>();
  /** Found in the middle of an event. */
  readonly #broken: string[] = [];
  #serverBackup: Pick<FakeServer, "rows" | "locations"> | null = null;
  #serverLosses = 0;
  #places = 0;

  constructor() {
    for (const name of ["phone", "computer"]) this.world.addDevice(name);
    this.world.onStored = (user, book, row, replaced) => {
      const { sentAt } = this.world.arrivals.get(row) as { sentAt: number };
      const moves = this.#movesOf(user, book, row, sentAt);
      for (const move of moves) move.reachedServer = true;
      if (!replaced) return;
      const known = this.#movesOf(user, book, replaced).some((old) =>
        moves.some((move) => comesAfter(move, old)),
      );
      if (!known) {
        this.#broken.push(`${text(placeOf(row))} replaced ${text(placeOf(replaced))} unknowingly`);
      }
    };
  }

  async run(events: Event[]): Promise<void> {
    for (const [index, event] of events.entries()) {
      this.world.now += 1;
      await this.#apply(event);
      this.#checkSentIsSent(event);
      demand(!this.#broken.length, `${this.#broken[0]} after ${text(event)}`);
      this.#planProbes(`${index}. ${text(event)}`);
    }
    await this.#heal();
    await Promise.all(this.#probes.map((probe) => this.#runProbe(probe)));
  }

  // Events

  async #apply(event: Event): Promise<void> {
    const { world } = this;
    if (event.do === "wait") return world.advance(event.ms);
    if (!("device" in event)) return this.#serverEvent(event.do);

    const device = world.devices[event.device] ?? world.devices[0];
    switch (event.do) {
      case "openTab":
        if (device.tabs.length < 3) await this.#openBook(this.#openTab(device), BOOKS[0]);
        return;
      case "kill":
        return this.#kill(device, event.survives, event.stale);
      case "offline":
        device.online = false;
        return;
      case "networkBack":
        device.online = true;
        return;
      case "online":
        device.online = true;
        for (const tab of device.tabs) tab.wake();
        return;
      case "fate":
        (event.of === "PUT" ? device.putFates : device.getFates).push(event.fate);
        return;
      case "session":
        device.session = event.user;
        return;
      case "clock":
        device.clock += event.by;
        device.clockChanges.push(world.now);
        return;
      case "backup":
        await this.#backup(device);
        return;
      case "restore":
        return this.#restore(device);
      case "clone":
        return this.#clone(device);
      case "localStorageFull":
        // Two tabs then order their moves by the commit alone, which a dropped connection delays.
        device.full = !device.tabs.some(({ dropped }) => dropped);
        return;
      case "localStorageFree":
        // A tab would number its next move without knowing of another one's.
        if (this.#knowsAll(device)) device.full = false;
        return;
    }

    let tab = device.tabs[event.tab % device.tabs.length];
    if (!tab) await this.#openBook((tab = this.#openTab(device)), BOOKS[0]);
    switch (event.do) {
      case "openBook":
        return this.#openBook(tab, BOOKS[event.book]);
      case "closeTab":
        this.#expectLastSend(tab);
        tab.places.leave();
        tab.die();
        return this.#loseUncopied(device);
      case "visible":
        return tab.wake();
      case "disconnect":
        if (tab.device.full) return;
        tab.dropped = true;
        for (const db of tab.connections) db.close();
        return;
      case "scrollByCode": {
        // Nothing of the reader's own: only what a later jump leaves is different.
        const screen = this.#screen(tab);
        if (screen.here) screen.here = this.#newPlace();
        return;
      }
      default:
        return this.#readerMoves(tab, event.do, event.then);
    }
  }

  #serverEvent(what: "recreateServer" | "saveServer" | "restoreServer"): void {
    const { server } = this.world;
    if (what === "saveServer" || (what === "restoreServer" && !this.#serverBackup)) {
      this.#serverBackup = { rows: new Map(server.rows), locations: new Map(server.locations) };
    } else if (what === "recreateServer") {
      server.rows.clear();
      server.locations.clear();
      this.world.see("server recreated");
    } else if (this.#serverBackup) {
      server.rows = new Map(this.#serverBackup.rows);
      server.locations = new Map(this.#serverBackup.locations);
      this.world.see("server restored");
    }
    if (what !== "saveServer") this.#serverLosses++;
  }

  #openTab(device: Device): Tab {
    const user = device.session ?? this.#lastUser.get(device) ?? 1;
    this.#lastUser.set(device, user);
    return device.openTab(user);
  }

  #screen(tab: Tab): Screen {
    return this.#screens.get(tab) as Screen;
  }

  #newPlace(): Place {
    const n = ++this.#places;
    return n % 7
      ? { page: 1 + (n % 40), word: n, scroll: 0 }
      : { page: 1 + (n % 40), word: -1, scroll: 1 / n };
  }

  #reading(device: Device, user: number, book: string): Reading {
    let reading = this.#readings.find(
      (known) => known.device === device && known.user === user && known.book === book,
    );
    if (!reading) {
      reading = { device, user, book, steps: [], onlyIn: null };
      this.#readings.push(reading);
    }
    return reading;
  }

  async #readerMoves(
    tab: Tab,
    how: "move" | "jump" | "back" | "forward",
    then: Settle,
  ): Promise<void> {
    // Without localStorage only the commits order the moves of two tabs.
    if (tab.device.full) await this.world.settle();
    const screen = this.#screen(tab);
    const { places } = tab;
    const { book } = screen;
    const { behind, ahead } = screen;
    demand(text(places.backTarget(book)) === text(behind.at(-1) ?? null), "Back leads elsewhere");
    demand(text(places.forwardTarget(book)) === text(ahead[0] ?? null), "Forward leads elsewhere");
    const leaving = screen.here ?? this.#newPlace();
    if ((how === "back" && !behind.length) || (how === "forward" && !ahead.length)) return;

    let saved: Promise<boolean>;
    if (how === "move") {
      screen.here = this.#newPlace();
      saved = places.move(book, screen.here);
    } else if (how === "jump") {
      screen.here = this.#newPlace();
      screen.behind = [...behind, leaving].slice(-99);
      screen.ahead = [];
      saved = places.jump(book, leaving, screen.here);
    } else if (how === "back") {
      screen.here = behind.at(-1) as Place;
      screen.behind = behind.slice(0, -1);
      screen.ahead = [leaving, ...ahead];
      saved = places.back(book, leaving);
    } else {
      screen.here = ahead[0];
      screen.behind = [...behind, leaving];
      screen.ahead = ahead.slice(1);
      saved = places.forward(book, leaving);
    }

    const reading = this.#reading(tab.device, tab.user, book);
    const move: Move = {
      user: tab.user,
      book,
      at: this.world.now,
      here: screen.here,
      behind: screen.behind,
      ahead: screen.ahead,
      tab,
      after: this.#optionsOf(reading).filter(isMove),
      reachedServer: false,
    };
    const step: Step = { options: [move], stored: false, copied: !tab.device.full };
    this.#moves.push(move);
    reading.steps.push(step);
    if (!step.copied) reading.onlyIn = "indexedDB";
    void saved.then((stored) => {
      step.stored ||= stored;
    });
    if (then === "all") {
      await this.world.settle();
      demand(step.stored, "a move is not stored though nothing is in its way");
    } else {
      for (let i = 0; i < then; i++) await new Promise((resolve) => setImmediate(resolve));
    }
  }

  async #openBook(tab: Tab, book: string): Promise<void> {
    const { world } = this;
    const reading = this.#reading(tab.device, tab.user, book);
    const rows = [...world.server.rowsOf(tab.user, book)];
    const latest = {};
    this.#openings.set(tab, latest);
    const opening = await world.until(tab.places.open(book));
    const own = this.#matching(reading, opening, tab);
    reading.onlyIn = tab.device.full ? "indexedDB" : null;

    const screen: Screen = {
      book,
      behind: own?.behind ?? [],
      here: own?.here ?? null,
      ahead: own?.ahead ?? [],
    };
    const { from } = opening;
    if (from) {
      world.see("another device's place opened");
      this.#checkNewer(reading, own, from);
      if (own) screen.behind = [...own.behind, own.here].slice(-99);
      screen.here = opening.place;
      screen.ahead = [];
    }
    this.#screens.set(tab, screen);
    const unoffered = from ? null : this.#laterAtServer(tab, own, rows, book);
    void opening.offer
      .then((offer) => {
        if (offer) world.see("a newer place offered later");
        if (offer) this.#checkNewer(reading, own, offer);
        if (unoffered && this.#openings.get(tab) === latest)
          this.#checkOffered(unoffered, reading, offer);
      })
      .catch((error: Error) => this.#broken.push(error.message));
  }

  #laterAtServer(tab: Tab, own: Move | null, rows: Row[], book: string): Unoffered | null {
    const losses = this.#serverLosses;
    const others = rows
      .map((newer) => ({ newer, moves: this.#movesOf(tab.user, book, newer, newer.readAt) }))
      .filter(({ moves }) => !own || !moves.some((move) => comesAfter(own, move)));
    if (!others.length) return null;
    const { newer, moves } = others.reduce((a, b) => (b.newer.readAt > a.newer.readAt ? b : a));
    // A delayed request makes a place look later than it is.
    const at = Math.max(...moves.map((move) => move.at));
    if (!own) return { tab, newer, at, losses };
    const sent = rows.find((row) => isRow(own, row));
    // The device sees the server's times later by what its question takes: under 10 s.
    const visible = newer.readAt - 10_000 > Math.max(own.at, sent?.readAt ?? 0);
    return visible && at > own.at ? { tab, newer, at, losses } : null;
  }

  #checkOffered(
    { tab, newer, at, losses }: Unoffered,
    { user, book }: Reading,
    offer: DevicePlace | null,
  ): void {
    if (!tab.alive || losses !== this.#serverLosses) return;
    if (this.world.devices.some(({ clockChanges }) => clockChanges.length)) return;
    // Its device has read on.
    if (!this.world.server.rowsOf(user, book).includes(newer)) return;
    this.world.see("later place offered");
    const moves = offer ? this.#movesOf(user, book, offer) : [];
    const rows = this.world.server.rowsOf(user, book);
    // A move that has just arrived late can look newer than it is.
    const looksNewer = ({ readAt, ...row }: Row) =>
      readAt >= newer.readAt && moves.some((move) => isRow(move, row));
    if (moves.some((move) => move.at >= at) || rows.some(looksNewer)) return;
    this.#broken.push(
      `offered ${text(offer && placeOf(offer))}, not the later ${text(placeOf(newer))}`,
    );
  }

  /** The reader's move that the opened place is; a place nobody chose is a violation. */
  #matching(reading: Reading, { own, place, from }: Opening, tab: Tab): Move | null {
    const options = this.#optionsOf(reading);
    if (!own) {
      const nothing = !options.length || options.includes(null);
      demand(nothing, `opened nothing, but the last move was to ${heres(options)}`);
      reading.steps = [];
      return null;
    }
    const moves = options.filter(isMove).filter(({ here }) => text(here) === text(own));
    demand(moves.length, `opened ${text(own)}, but the last move was to ${heres(options)}`);
    if (!from) demand(text(place) === text(own), `opened ${text(place)} instead of ${text(own)}`);
    const { places } = tab;
    const around = text([places.backTarget(reading.book), places.forwardTarget(reading.book)]);
    const possible = moves.filter((move) => from || aroundOf(move) === around);
    demand(possible.length, `Back and Forward lead to ${around}`);
    // Back and Forward repeat places, so only the device can tell which of the same ones it holds.
    const key = text(["places", [reading.user, reading.book]]);
    const held = tab.device.disk.committed.get(key)?.value as RowPlace | undefined;
    const move = possible.find((one) => held && isRow(one, held)) ?? possible[0];
    // Both copies hold it from now on.
    const step = reading.steps.at(-1) as Step;
    step.options = [move];
    step.stored = true;
    step.copied ||= !tab.device.full;
    return move;
  }

  #checkNewer({ user, book }: Reading, own: Move | null, place: DevicePlace): void {
    const moves = this.#movesOf(user, book, place);
    demand(moves.length, `opened ${text(placeOf(place))}, which no device has read`);
    if (!own || this.world.devices.some(({ clockChanges }) => clockChanges.length)) return;
    // The way to the server makes a place look younger, by at most a delayed request and its retry.
    demand(
      moves.some((move) => move.at > own.at - 60_000),
      "an older place of another device replaced a newer one",
    );
  }

  /** The moves that a place at the server may be. */
  #movesOf(user: number, book: string, row: RowPlace, before = Infinity): Move[] {
    return this.#moves.filter(
      (move) => move.user === user && move.book === book && move.at <= before && isRow(move, row),
    );
  }

  /** A tab closed while online has sent its last move. */
  #expectLastSend(tab: Tab): void {
    const { device, user } = tab;
    const { boot } = device;
    if (!device.online || device.session !== user || device.putFates.length) return;
    // An old copy may first have to become another device.
    if (this.#oldCopies.has(device)) return;
    for (const reading of this.#of(device)) {
      const move = this.#optionsOf(reading).at(-1);
      if (!move || move.tab !== tab) continue;
      this.world.at(100, () => {
        const there = this.#moves.some((one) => one.reachedServer && comesAfter(one, move));
        if (there || device.boot !== boot) return;
        this.#broken.push(`a closed tab has not sent ${text(move.here)}`);
      });
    }
  }

  // Losses

  async #kill(
    device: Device,
    survives: "both" | "indexedDB" | "localStorage",
    stale: number,
  ): Promise<void> {
    for (const tab of device.tabs) tab.die();
    await this.world.settle();
    // Nothing covers the loss of both copies.
    if (this.#of(device).some(({ onlyIn }) => onlyIn)) survives = "both";
    this.world.see(`killed, survives: ${survives}`);
    if (survives === "both") return this.#loseUncopied(device);
    for (const reading of this.#of(device)) reading.onlyIn = survives;
    if (survives === "localStorage") {
      device.disk = new (device.disk.constructor as new () => Device["disk"])();
      return;
    }
    device.boot++;
    device.storage = new Map(device.olderStorage.at(-stale) ?? []);
    if (!stale) device.storage = new Map();
    device.olderStorage = [];
    for (const reading of this.#of(device)) {
      this.#lose(
        reading,
        reading.steps.findLastIndex(({ stored }) => stored),
      );
    }
  }

  /** Moves that neither storage has taken yet go with their tab. */
  async #loseUncopied(device: Device): Promise<void> {
    await this.world.settle();
    for (const reading of this.#of(device)) {
      const kept = reading.steps.findLastIndex(({ stored, copied }) => stored || copied);
      const last = reading.steps.at(-1);
      if (kept === reading.steps.length - 1 || !last?.options.length) continue;
      this.world.see("uncopied move lost with its tab");
      device.boot++;
      this.#lose(reading, kept);
    }
  }

  /** From now on the device may hold the last kept step or any later one. */
  #lose(reading: Reading, kept: number): void {
    const possible = reading.steps.splice(Math.max(kept, 0));
    if (!possible.length) return;
    if (possible.length > 1) this.world.see("uncommitted move at a kill");
    if (possible.length > 1 || kept < 0) this.#oldCopies.add(reading.device);
    const [{ stored, copied }] = possible;
    reading.steps.push({
      options: [...(kept < 0 ? [null] : []), ...possible.flatMap(({ options }) => options)],
      stored: kept >= 0 && stored,
      copied: kept >= 0 && copied,
    });
  }

  #optionsOf(reading: Reading): (Move | null)[] {
    return reading.steps.at(-1)?.options ?? [];
  }

  #knowsAll(device: Device): boolean {
    const last = this.#of(device).flatMap((reading) => this.#optionsOf(reading).filter(isMove));
    return device.tabs.every((tab) => last.every((move) => move.tab === tab));
  }

  #of(device: Device): Reading[] {
    return this.#readings.filter((reading) => reading.device === device);
  }

  async #backup(device: Device): Promise<Backup> {
    await this.world.settle();
    const backup = {
      storage: new Map(device.storage),
      disk: device.disk.clone(),
      readings: this.#of(device).map(({ user, book, steps, onlyIn }) => {
        const stored = steps.findLastIndex((step) => step.stored);
        const kept = steps.slice(Math.max(stored, 0)).map((step) => ({ ...step }));
        return { user, book, onlyIn, steps: kept };
      }),
    };
    this.#backups.set(device, backup);
    return backup;
  }

  #install(device: Device, { storage, disk, readings }: Backup): void {
    this.#oldCopies.add(device);
    device.storage = new Map(storage);
    device.olderStorage = [];
    device.disk = disk.clone();
    for (const reading of this.#of(device)) Object.assign(reading, { steps: [], onlyIn: null });
    for (const { user, book, steps, onlyIn } of readings) {
      const copies = steps.map((step) => ({ ...step }));
      Object.assign(this.#reading(device, user, book), { steps: copies, onlyIn });
    }
  }

  async #restore(device: Device): Promise<void> {
    const backup = this.#backups.get(device);
    if (!backup) return void (await this.#backup(device));
    for (const tab of device.tabs) tab.die();
    await this.world.settle();
    this.world.see("device restored from a backup");
    device.boot++;
    device.full = false;
    this.#install(device, backup);
  }

  /** A second phone set up from this one's backup; both stay in use. */
  async #clone(device: Device): Promise<void> {
    if (this.world.devices.length > 2) return;
    const backup = await this.#backup(device);
    const clone = this.world.addDevice("clone");
    clone.clock = device.clock;
    clone.clockChanges = [...device.clockChanges];
    this.#install(clone, backup);
    this.#oldCopies.add(device);
  }

  // Checks

  /** A tab that calls the place sent must have a server that once took it. */
  #checkSentIsSent(event: Event): void {
    for (const reading of this.#readings) {
      const [move, ...others] = this.#optionsOf(reading);
      if (!move || others.length || move.reachedServer) continue;
      for (const tab of reading.device.tabs) {
        if (tab.user !== reading.user) continue;
        // Without localStorage a tab learns of another tab's move only when it asks the database.
        if (tab !== move.tab && !reading.steps.at(-1)?.copied) continue;
        demand(tab.places.isUnsent(reading.book), `a place counts as sent after ${text(event)}`);
      }
    }
  }

  // Taken now, opened at the end: opening it here would give the open tabs time to finish.
  #planProbes(after: string): void {
    for (const reading of this.#readings) {
      const { device } = reading;
      const step = reading.steps.at(-1);
      // Until a move is in either storage, closing the tab may lose it.
      if (step && !step.stored && !step.copied) continue;
      const options = this.#optionsOf(reading);
      if (!step || !options.length) continue;
      const last = options.at(-1);
      const seen = text([
        [...device.storage],
        [...device.disk.committed.keys()],
        options.length,
        last?.at,
      ]);
      if (this.#lastProbe.get(reading) === seen) continue;
      this.#lastProbe.set(reading, seen);
      this.#probes.push({
        reading,
        options,
        storage: new Map(device.storage),
        disk: device.disk.clone(),
        after,
      });
    }
  }

  async #runProbe({ reading, options, storage, disk, after }: Probe): Promise<void> {
    const opening = await this.#reopen(storage, disk, reading);
    if (!opening.own && options.includes(null)) return;
    const moves = options.filter(isMove).filter(({ here }) => text(here) === text(opening.own));
    demand(
      moves.length,
      `reopened at ${text(opening.own)} after ${after}, ` +
        `the last move on the ${reading.device.name} was to ${heres(options)}`,
    );
    demand(text(opening.place) === text(opening.own), "reopened offline at another device's place");
    const { places } = opening;
    const around = text([places.backTarget(reading.book), places.forwardTarget(reading.book)]);
    demand(
      moves.some((move) => aroundOf(move) === around),
      `Back and Forward lead to ${around} after ${after}`,
    );
  }

  /** The book opened offline on a copy of the device, in a world of its own. */
  async #reopen(
    storage: Map<string, string>,
    disk: Device["disk"],
    { user, book }: Reading,
  ): Promise<Opening & { places: Places }> {
    const world = new World();
    const device = world.addDevice("copy");
    device.storage = new Map(storage);
    device.disk = disk.clone();
    device.online = false;
    const { places } = device.openTab(user);
    const opening = await world.until(places.open(book));
    return { ...opening, places };
  }

  // The network heals

  async #heal(): Promise<void> {
    const { world } = this;
    for (const device of world.devices) {
      device.online = true;
      device.full = false;
      device.putFates = [];
      device.getFates = [];
    }
    await world.advance(75_000);
    this.#checkOpenTabsHaveSent();

    // Twice: a copy not in use learns only when opened that another one has read on.
    for (const device of [...world.devices, ...world.devices]) {
      for (const user of new Set(this.#of(device).map((reading) => reading.user))) {
        device.session = user;
        const tab = this.#openTab(device);
        for (const reading of this.#of(device)) {
          if (reading.user === user) await this.#openBook(tab, reading.book);
        }
        await world.advance(60_000);
        tab.die();
      }
    }
    // A tab left behind in another account's session keeps asking; only it may.
    for (const device of world.devices)
      for (const tab of device.tabs) if (tab.user !== device.session) tab.die();
    await world.advance(60_000);
    demand(!this.#broken.length, this.#broken[0]);
    const requests = world.requests;
    await world.advance(120_000);
    demand(world.requests === requests, "requests go on though everything is sent");

    for (const reading of this.#readings) this.#checkServerHas(reading);
    for (const reading of this.#readings) await this.#checkCurrent(reading);
  }

  #checkOpenTabsHaveSent(): void {
    for (const reading of this.#readings) {
      const { device, user, book } = reading;
      const [move, ...others] = this.#optionsOf(reading);
      if (
        !move ||
        others.length ||
        move.tab.device !== device ||
        !move.tab.alive ||
        device.session !== user
      )
        continue;
      demand(move.reachedServer, `an open tab has not sent ${text(move.here)} of ${book}`);
      this.world.see("an open tab sent by itself");
    }
  }

  #checkServerHas({ device, user, book, steps }: Reading): void {
    const rows = this.world.server.rowsOf(user, book);
    const own = rows.filter(({ device_name: name }) => name === device.name);
    demand(own.length <= 1 || this.#oldCopies.has(device), `the ${device.name} became two devices`);
    const options = (steps.at(-1)?.options ?? []).filter(isMove);
    if (!options.length) return;
    const row = rows.find((one) => options.some((option) => isRow(option, one)));
    demand(
      row,
      `the server has ${text(rows)}, the last move on the ${device.name} was to ${heres(options)}`,
    );
    const { sentAt, at: arrivedAt } = this.world.arrivals.get(row) as {
      sentAt: number;
      at: number;
    };
    // Back and Forward repeat a move exactly, so any of the same ones may be the one sent.
    const same = this.#movesOf(user, book, row, sentAt);
    const unclear = this.world.devices.some(({ clockChanges }) =>
      clockChanges.some((change) => same.some(({ at }) => change > at && change <= sentAt)),
    );
    if (unclear) return;
    const errors = same.map(({ at }) => row.readAt - (at + arrivedAt - sentAt));
    demand(errors.includes(0), `the server's reading time is ${text(errors)} ms off`);
    this.world.see("exact reading time at the server");
  }

  /** Every device opens the place read last, and can reach all the others. */
  async #checkCurrent(reading: Reading): Promise<void> {
    const { device, user, book } = reading;
    const rows = this.world.server.rowsOf(user, book);
    if (!rows.length) return;
    const latest = Math.max(...rows.map(({ readAt }) => readAt));
    const current = rows.filter(({ readAt }) => readAt === latest);
    const location = this.world.server.locations.get(`${user}:${book}`);
    demand(
      current.some(({ page, word }) => page === location?.page && word === location.word),
      "the library shows another place than the newest",
    );
    device.session = user;
    const tab = device.openTab(user);
    const opening = await this.world.until(tab.places.open(book));
    // Sent late or after a clock change, a move can look newer than the ones made after it.
    const own = this.#optionsOf(reading).find(isMove);
    const knewIt = current.every((row) =>
      this.#movesOf(user, book, row).some((move) => own && comesAfter(own, move)),
    );
    demand(
      current.some((row) => text(placeOf(row)) === text(opening.place)) || knewIt,
      `the ${device.name} opens ${text(opening.place)}, the newest place is ${text(current.map(placeOf))}`,
    );
    const listed = await this.world.until(tab.places.devices(book));
    demand(
      text(listed.map(({ device: id }) => id).sort()) ===
        text(rows.map(({ device: id }) => id).sort()),
      "a device is missing in the list of places",
    );
    if (this.#optionsOf(reading).length)
      demand(!tab.places.isUnsent(book), "a sent place counts as unsent");
    tab.die();
  }
}

function placeOf({ page, word, scroll }: Place): Place {
  return { page, word, scroll };
}

/** The same move, or one of a copy that knew it. */
function comesAfter(move: Move, old: Move): boolean {
  const checked = new Set<Move>();
  const queue = [move];
  for (let one = queue.pop(); one; one = queue.pop()) {
    if (one === old) return true;
    if (one.at < old.at || checked.has(one)) continue;
    checked.add(one);
    queue.push(...one.after);
  }
  return false;
}

type RowPlace = Place & Pick<Row, "history" | "current">;

function isRow({ here, behind, ahead }: Move, row: RowPlace): boolean {
  return (
    text(placeOf(row)) === text(here) &&
    text(row.history) === text([...behind, here, ...ahead]) &&
    row.current === behind.length
  );
}
