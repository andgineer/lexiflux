import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, expect, it, vi } from "vitest";
import CalibreView from "../src/settings/CalibreView.vue";
import { useSession } from "../src/stores/session";
import { BookServer, json } from "./support/bookServer";

afterEach(() => {
  vi.unstubAllGlobals();
});

it("lists eligible records on request and only converts the selected source", async () => {
  setActivePinia(createPinia());
  const session = useSession();
  session.boot = { ...new BookServer().boot(), single_user: true };
  session.online = true;
  const folder = "/Library";
  const catalog = { custom: null, detected: folder, count: 2, activity: [], index: null };
  const book = { id: 5, title: "Forest", author: "Ada", token: "source", format: "MOBI" };
  const second = { ...book, id: 8, title: "Sea", token: "other", format: "PDF" };
  const fetch = vi.fn()
    .mockResolvedValueOnce(json(catalog))
    .mockResolvedValueOnce(json({ folder, books: [book, second] }))
    .mockResolvedValueOnce(json(catalog))
    .mockResolvedValueOnce(json({ started: book.id }, 202))
    .mockResolvedValueOnce(json({ ...catalog, conversion: { ...book, state: "converting" } }))
    .mockResolvedValueOnce(json({ ...catalog, conversion: { ...book, state: "added" } }));
  vi.stubGlobal("fetch", fetch);
  const view = mount(CalibreView);
  const click = async (text: string) => {
    await view.findAll("button").find(button => button.text() === text)!.trigger("click");
    await flushPromises();
  };
  try {
    await flushPromises();
    expect(fetch).toHaveBeenCalledTimes(1);
    await click("Show eligible books");
    expect(fetch.mock.calls[1][0]).toBe("/api/calibre?exports=1");
    expect(fetch.mock.calls.every(([, init]) => !init.method)).toBe(true);
    await view.get('input[type="search"]').setValue("Forest");
    expect(view.text()).not.toContain("Sea");
    await click("Add EPUB");
    const posts = fetch.mock.calls.filter(([, init]) => init.method === "POST");
    expect(posts).toHaveLength(1);
    expect(JSON.parse(posts[0][1].body)).toEqual({ action: "convert", folder, id: 5, token: "source" });
    expect(view.text()).toContain("Converting “Forest”");
    expect(view.get('[aria-label="Add EPUB for Forest"]').attributes("disabled")).toBeDefined();
    await click("Check connection");
    expect(view.text()).toContain("Added an EPUB for “Forest”");
    await view.get('input[type="search"]').setValue("");
    expect(view.find('[aria-label="Add EPUB for Sea"]').exists()).toBe(true);
    fetch.mockResolvedValueOnce(json({
      ...catalog, index: { state: "ready", generated: [second], problems: [], total: 2, indexed: 2, failed: 0, lexical: 2, searchable: 2, percent: 100 },
    }));
    await click("Check connection");
    expect(view.find('[aria-label="Add EPUB for Sea"]').exists()).toBe(false);
    expect(view.find('[aria-label="Add EPUB for Forest"]').exists()).toBe(false);
    // A later Calibre edit removed that EPUB. The fresh list takes precedence.
    fetch.mockResolvedValueOnce(json({ folder, books: [book] }))
      .mockResolvedValueOnce(json({ ...catalog, conversion: { ...book, state: "added" } }));
    await click("Refresh list");
    expect(view.find('[aria-label="Add EPUB for Forest"]').exists()).toBe(true);
  } finally {
    view.unmount();
  }
});
