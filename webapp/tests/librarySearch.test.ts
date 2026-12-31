import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";
import LibraryChat from "../src/components/LibraryChat.vue";
import { readerUrl, safeCalibreUrl } from "../src/librarySearch";
import { useLibrary } from "../src/stores/library";
import { useSession } from "../src/stores/session";
import { json } from "./support/bookServer";

describe("Library card destinations", () => {
  it("opens the saved place without page, word or archive parameters", () => {
    expect(readerUrl({code: "a&b"})).toBe("/reader?book-code=a%26b");
  });

  it("accepts a selected Calibre record with a plain or hex-coded library name", () => {
    expect(safeCalibreUrl("calibre://show-book/My_Library/42", "42")).toBe(true);
    expect(safeCalibreUrl("calibre://show-book/_hex_-d090/42", "42")).toBe(true);
  });

  it.each(["javascript:alert(1)", "file:///tmp/path", "https://example.org",
    "calibre://show-book/_/42", "calibre://show-book/Test/12",
    "calibre://show-book/Test/42?next=x", "calibre://show-book/Test/42#other",
    "calibre://show-book/../Test/42", "calibre://view-book/Test/42",
  ])("rejects unsafe or mismatched actions %s", url => {
    expect(safeCalibreUrl(url, "42")).toBe(false);
  });
});

describe("Library chat revalidation", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("keeps an alias-only citation, deduplicates per turn and drops revoked aliases", async () => {
    setActivePinia(createPinia());
    useSession().online = true;
    vi.spyOn(useLibrary(), "refresh").mockResolvedValue();
    const first = {
      id: "L1", title: "Forest", author: "Ada", code: "forest", evidence: "Catalog metadata",
      language: "en", calibre: null,
    };
    const second = {
      ...first, id: "L2", title: "Woodland", code: null,
      calibre: { id: "42", library: "First", url: "calibre://show-book/First/42" },
    };
    const merged = { ...first, calibre: second.calibre };
    const answer = {
      event: "answer", conversation: "token", coverage: [], validated: [first, second],
    };
    const refresh = { conversation: "token", cards: [merged], redirects: { L2: "L1" } };
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(json({ ...answer, text: "[L2]", cards: [second] }))
      .mockResolvedValueOnce(json({ ...answer, text: "[L1] [L2]", cards: [first, second] }))
      .mockResolvedValueOnce(json(refresh))
      .mockResolvedValueOnce(json({
        ...answer, ...refresh, text: "Again [L2]", citations: ["L2"], validated: [merged],
      }))
      .mockResolvedValueOnce(json({ conversation: "token", cards: [first], redirects: {} })));
    const panel = mount(LibraryChat, {
      props: { visible: true, folder: "/First" },
      global: { stubs: { RouterLink: true } },
    });
    try {
      const ask = async () => {
        await panel.get("textarea").setValue("Which books?");
        await panel.get("form").trigger("submit");
        await flushPromises();
      };
      const counts = () => panel.findAll("article").map(turn => turn.findAll("section").length);
      await ask();
      await ask();
      expect(counts()).toEqual([1, 2]);
      window.dispatchEvent(new Event("focus"));
      await flushPromises();
      expect(counts()).toEqual([1, 1]);
      expect(panel.findAll("router-link-stub")).toHaveLength(2);
      await ask();
      expect(counts()).toEqual([1, 1, 1]);
      window.dispatchEvent(new Event("focus"));
      await flushPromises();
      expect(counts()).toEqual([0, 1, 0]);
    } finally {
      panel.unmount();
    }
  });

  it("reconciles older cards on follow-up and disables links during a folder switch", async () => {
    setActivePinia(createPinia());
    useSession().online = true;
    vi.spyOn(useLibrary(), "refresh").mockResolvedValue();
    const card = {
      id: "L1", title: "Forest", author: "Ada", code: null, evidence: "Catalog metadata",
      language: "en", calibre: { id: "42", library: "First", url: "calibre://show-book/First/42" },
    };
    const removed = { ...card, id: "L2", title: "Gone", code: "gone", calibre: null };
    const answer = { event: "answer", text: "Try these", coverage: [], conversation: "token" };
    let finish!: (response: Response) => void;
    const fetch = vi.fn()
      .mockResolvedValueOnce(json({ ...answer, cards: [card, removed], validated: [card, removed] }))
      .mockResolvedValueOnce(json({ ...answer, text: "Again", cards: [], validated: [card] }))
      .mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve; }));
    vi.stubGlobal("fetch", fetch);
    const panel = mount(LibraryChat, {
      props: { visible: true, folder: "/First" },
      global: { stubs: { RouterLink: true } },
    });
    try {
      const ask = async () => {
        await panel.get("textarea").setValue("Show me books");
        await panel.get("form").trigger("submit");
        await flushPromises();
      };
      await ask();
      expect(panel.text()).toContain("Gone");
      await ask();
      expect(panel.text()).not.toContain("Gone");
      expect(panel.get("a").attributes("href")).toBe(card.calibre.url);
      await panel.setProps({ folder: "/Second" });
      expect(panel.find("a").exists()).toBe(false);
      expect(JSON.parse(fetch.mock.calls[2][1].body)).toEqual({ refresh: true, conversation: "token" });
      finish(json({ cards: [], conversation: "new" }));
      await flushPromises();
      expect(panel.text()).not.toContain("Forest");
    } finally {
      panel.unmount();
    }
  });
});
