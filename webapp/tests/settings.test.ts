import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import AboutView from "../src/settings/AboutView.vue";
import { useAnki } from "../src/settings/anki";
import ArticleList from "../src/settings/ArticleList.vue";
import {
  type Article,
  formOf,
  type LanguageSettings,
  newForm,
  parametersOf,
  siteName,
  summary,
  titleFor,
} from "../src/settings/articles";
import { useWordsExport } from "../src/settings/wordsExport";
import { useSession } from "../src/stores/session";
import { BookServer, json } from "./support/bookServer";

describe("About Lexiflux", () => {
  it.each([
    ["ru", "ru/"],
    ["en", ""],
    ["sr", ""],
    [null, ""],
  ])("links to the available guide for %s", (language, path) => {
    setActivePinia(createPinia());
    useSession().boot = { ...new BookServer().boot(), user_language: language };
    const wrapper = mount(AboutView, {
      global: { stubs: { SettingsScreen: { template: "<div><slot /></div>" } } },
    });
    expect(wrapper.get("a").attributes("href")).toBe(`https://andgineer.github.io/lexiflux/${path}`);
    wrapper.unmount();
  });
});

const article = (id: number, title: string, type = "Translate", parameters = {}): Article => ({
  id,
  title,
  type,
  parameters: { model: "pool", ...parameters },
});

const SETTINGS: LanguageSettings = {
  code: "sr",
  name: "Serbian",
  user_language: "en",
  inline: { type: "Dictionary", parameters: { dictionary: "Google" } },
  articles: [article(1, "First"), article(2, "Second"), article(3, "Third")],
  kept_because: "",
  anki_connected: true,
  anki_instant: true,
  anki_deck: "Deck",
  languages: [],
  types: [],
  models: [
    { key: "pool", title: "Free pool", suffix: "", hint: "", efforts: [], tiers: [], defaults: {} },
    {
      key: "gpt",
      title: "GPT",
      suffix: "💰",
      hint: "",
      efforts: ["low", "high"],
      tiers: ["standard", "priority"],
      defaults: { effort: "low", tier: "priority" },
    },
  ],
  default_model: "gpt",
  translators: [{ value: "Google", label: "Google Translate", hint: "" }],
};

describe("the line under an article", () => {
  it.each([
    ["Translate", { model: "pool" }, "Free pool"],
    ["Translate", { model: "gpt", effort: "low", tier: "priority" }, "GPT"],
    ["Translate", { model: "gpt", effort: "high" }, "GPT, high reasoning, model default processing"],
    ["Translate", { model: "gone" }, "gone, no longer offered"],
    ["Dictionary", { dictionary: "Google" }, "Dictionary, Google Translate"],
    ["Site", { url: "https://a.com", window: false }, "Website, opens with a button"],
    ["Site", { url: "https://a.com" }, "Website, opens in a new window"],
  ])("%s %j", (type, parameters, line) => {
    expect(summary({ type, parameters }, SETTINGS)).toBe(line);
  });
});

describe("an article", () => {
  it("starts with the usual model and what is best for it", () => {
    expect(newForm(SETTINGS)).toMatchObject({ type: "In depth", model: "gpt", effort: "low", tier: "priority" });
  });

  it.each([
    ["Site", { url: "https://a.com", window: true }],
    ["Dictionary", { dictionary: "Google" }],
    ["AI", { model: "gpt", effort: "", tier: "standard", prompt: "Why {word}?" }],
    ["Origin", { model: "gpt", effort: "low", tier: "" }],
  ])("%s sends only what it uses", (type, parameters) => {
    expect(parametersOf(formOf({ type, parameters }, SETTINGS))).toEqual(parameters);
  });

  it("is named by what it shows, unlike the others", () => {
    const form = newForm(SETTINGS);
    expect(titleFor(form, SETTINGS)).toBe("In depth 💰");
    const taken = { ...SETTINGS, articles: [article(1, "In depth 💰"), article(2, "In depth 💰 1")] };
    expect(titleFor(form, taken)).toBe("In depth 💰 2");
    expect(titleFor({ ...form, type: "Site", url: "https://www.linguee.com/x" }, SETTINGS)).toBe("linguee");
  });

  it("an address that is none yet names itself", () => {
    expect(siteName("exam")).toBe("exam");
  });
});

describe("the order of articles", () => {
  const list = () =>
    mount(ArticleList, {
      props: { articles: SETTINGS.articles, address: "/x", lineOf: () => "" },
      global: { stubs: { RouterLink: true } },
      attachTo: document.body,
    });
  const order = (wrapper: ReturnType<typeof list>) =>
    (wrapper.emitted("order") as Article[][][] | undefined)?.map(([articles]) => articles.map(({ id }) => id));

  it("changes with the arrow keys, told to a screen reader", async () => {
    const wrapper = list();
    await wrapper.get('[aria-label="Move Second"]').trigger("keydown", { key: "ArrowUp" });
    await wrapper.get('[aria-label="Move Second"]').trigger("keydown", { key: "ArrowDown" });
    expect(order(wrapper)).toEqual([[2, 1, 3], [1, 3, 2]]);
    expect(wrapper.get("[role=status]").text()).toBe("Second is now 3 of 3");
    wrapper.unmount();
  });

  it("stays at the ends", async () => {
    const wrapper = list();
    await wrapper.get('[aria-label="Move First"]').trigger("keydown", { key: "ArrowUp" });
    await wrapper.get('[aria-label="Move Third"]').trigger("keydown", { key: "ArrowDown" });
    expect(order(wrapper)).toBeUndefined();
    wrapper.unmount();
  });

  it("changes with buttons", async () => {
    const wrapper = list();
    await wrapper.get('[aria-label="Move First"]').trigger("click");
    const [up, down] = wrapper.findAll(".moves button");
    expect(up.attributes("disabled")).toBeDefined();
    await down.trigger("click");
    expect(order(wrapper)).toEqual([[2, 1, 3]]);
    wrapper.unmount();
  });

  it("a button for moving keeps the focus, at the end its article does", async () => {
    const wrapper = list();
    await wrapper.get('[aria-label="Move Third"]').trigger("click");
    const take = async () => {
      const orders = wrapper.emitted("order") as Article[][][];
      await wrapper.setProps({ articles: orders[orders.length - 1][0] });
    };
    for (const focused of ["Move up", "Move Third"]) {
      (document.activeElement as HTMLElement).blur();
      const up = wrapper.findAll(".moves button")[0];
      const pressed = up.trigger("click");
      await take();
      await pressed;
      await nextTick();
      const { activeElement } = document;
      expect(activeElement?.getAttribute("aria-label") ?? activeElement?.textContent?.trim()).toBe(focused);
    }
    wrapper.unmount();
  });
});

type Answer = Response | Error | (() => Response);

describe("slow work", () => {
  let asked: { method: string; url: string; body: Record<string, unknown> | null }[];
  let answers: Answer[];
  const EMPTY = { login: null, own: false, sync: null, languages: [] };
  const anki = (state: string, more = {}) => {
    const { id } = asked.find(({ method }) => method === "POST")?.body ?? {};
    return json({ ...EMPTY, work: { id, kind: "connect", state, error: "", warning: null, ...more } });
  };

  beforeEach(() => {
    setActivePinia(createPinia());
    asked = [];
    answers = [];
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
      if (url.includes("/sw.js") || url.includes("/api/boot")) return json({});
      asked.push({ method: init.method ?? "GET", url, body: JSON.parse(String(init.body ?? "null")) });
      const answer = answers.length > 1 ? answers.shift() : answers[0];
      if (answer instanceof Error) throw answer;
      return typeof answer === "function" ? answer() : (answer as Response);
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  async function ended<T>(work: Promise<T>): Promise<T> {
    let isOver = false;
    void work.finally(() => (isOver = true));
    while (!isOver) await vi.advanceTimersByTimeAsync(1_000);
    return work;
  }

  it("is waited for however long it takes, and started once", async () => {
    const minutes = 20;
    answers = [...Array(minutes * 60).fill(() => anki("working")), () => anki("done")];
    const store = useAnki();
    const work = store.start("connect", { username: "a", password: "secret" });
    expect(await store.start("connect", { username: "a", password: "secret" })).toBe(false);
    expect(await ended(work)).toBe(true);
    expect(asked.filter(({ method }) => method === "POST")).toHaveLength(1);
    expect(store.done).toBe("Connected to AnkiWeb.");
    expect(store.kind).toBeNull();
  });

  it("goes on after a failing server and a server started anew, under the same name", async () => {
    answers = [
      () => anki("working"),
      json({}, 500),
      () => anki("working"),
      () => json({ ...EMPTY, work: null }),
      () => anki("done"),
    ];
    const store = useAnki();
    expect(await ended(store.start("connect", { password: "secret" }))).toBe(true);
    const sent = asked.filter(({ method }) => method === "POST").map(({ body }) => body?.id);
    expect(sent.length).toBeGreaterThan(1);
    expect(new Set(sent).size).toBe(1);
  });

  const other = (state: string) => () =>
    json({ ...EMPTY, work: { id: "other", kind: "disconnect", state, error: "", warning: null } });
  const posts = () => asked.filter(({ method }) => method === "POST");

  it("whose start was lost is not started over what another device did since", async () => {
    answers = [new TypeError("no network"), other("done")];
    const store = useAnki();
    store.state = { ...EMPTY, work: null };
    expect(await ended(store.start("connect", { password: "secret" }))).toBe(false);
    expect(posts()).toHaveLength(1);
    expect(store.problem).toContain("from another device");
    expect(store.done).toBe("");
  });

  it("whose start was lost is started when the server knows nothing newer", async () => {
    answers = [new TypeError("no network"), other("done"), () => anki("working"), () => anki("done")];
    const store = useAnki();
    store.state = (await other("done")().json()) as typeof store.state;
    expect(await ended(store.start("connect", { password: "secret" }))).toBe(true);
    expect(posts()).toHaveLength(2);
  });

  it("waits for the work of another device and is done after it", async () => {
    answers = [other("working"), other("working"), other("done"), () => anki("working"), () => anki("done")];
    const store = useAnki();
    expect(await ended(store.start("connect", { password: "secret" }))).toBe(true);
    expect(posts()).toHaveLength(2);
  });

  it("tells why it failed", async () => {
    answers = [() => anki("failed", { error: "AnkiWeb rejected it." })];
    const store = useAnki();
    expect(await ended(store.start("connect"))).toBe(false);
    expect(store.problem).toBe("AnkiWeb rejected it.");
  });

  it("started before the app was opened is followed", async () => {
    const work = { id: "old", kind: "disconnect" as const, error: "", warning: null };
    const store = useAnki();
    answers = [json({ ...EMPTY, work: { ...work, state: "done" } })];
    store.show({ ...EMPTY, work: { ...work, state: "working" } });
    expect(store.kind).toBe("disconnect");
    await vi.advanceTimersByTimeAsync(3_000);
    await nextTick();
    expect(store.done).toBe("Disconnected from AnkiWeb.");
    expect(asked.every(({ method }) => method === "GET")).toBe(true);
  });

  it("a password stays in no store and nowhere on the device", async () => {
    localStorage.clear();
    sessionStorage.clear();
    answers = [() => anki("done")];
    const store = useAnki();
    await ended(store.start("connect", { username: "a", password: "secret-9" }));
    expect(JSON.stringify(store.$state)).not.toContain("secret-9");
    expect(JSON.stringify([{ ...localStorage }, { ...sessionStorage }])).not.toContain("secret-9");
    expect(asked.map(({ url }) => url).join()).not.toContain("secret-9");
  });

  it("an export whose file is gone with a restart is made again", async () => {
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:1", revokeObjectURL() {} }));
    const done = () => {
      const { id } = asked.find(({ method }) => method === "POST")?.body ?? {};
      return json({ work: { id, state: "done", error: "", words: 1, skipped: null, name: "a.csv" } });
    };
    const file = () => new Response("Term", { headers: { "Content-Type": "text/csv" } });
    answers = [done, done, json({}, 404), json({ work: null }), done, done, file, json({})];
    const store = useWordsExport();
    const order = { language: "sr", since: "", deck: "", method: "csvFile" as const };
    expect(await ended(store.start(order))).toBe(true);
    expect(store.done).toBe("Exported 1 word to a.csv.");
    const sent = posts().map(({ body }) => body?.id);
    expect(sent).toEqual([sent[0], sent[0]]);
    expect(asked.at(-1)).toMatchObject({ method: "DELETE", url: `/api/export-words/${sent[0]}` });
  });
});
