/** What was typed outlives a reload and a new login in the same tab, not the tab. */
export class Draft<T extends object> {
  readonly #key: string;

  constructor(user: number | undefined, name: string) {
    this.#key = `lexiflux-draft-${user}-${name}`;
  }

  read(): Partial<T> {
    try {
      return (JSON.parse(sessionStorage.getItem(this.#key) ?? "{}") as Partial<T> | null) ?? {};
    } catch {
      return {};
    }
  }

  keep(typed: T): void {
    this.#store(typed);
  }

  #store(typed: object): void {
    try {
      sessionStorage.setItem(this.#key, JSON.stringify(typed));
    } catch {
      // Too long a text, or no storage: it is still on the screen.
    }
  }

  /** Only what differs from what was loaded: the rest may be newer on the server later. */
  keepChanges(entered: T, loaded: T): void {
    const names = Object.keys(loaded) as (keyof T)[];
    const changed = names.filter((name) => entered[name] !== loaded[name]);
    if (changed.length) this.#store(Object.fromEntries(changed.map((name) => [name, entered[name]])));
    else this.drop();
  }

  drop(): void {
    try {
      sessionStorage.removeItem(this.#key);
    } catch {
      // No storage, nothing kept.
    }
  }
}
