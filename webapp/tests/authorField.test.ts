import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import AuthorField from "../src/components/AuthorField.vue";
import { json } from "./support/bookServer";

const answers = new Map<string, (response: Response) => void>();

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  answers.clear();
  setActivePinia(createPinia());
  vi.stubGlobal(
    "fetch",
    (url: string) =>
      new Promise((settle) => answers.set(decodeURIComponent(url.split("author=")[1]), settle)),
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function field() {
  const wrapper = mount(AuthorField, {
    props: {
      modelValue: "",
      "onUpdate:modelValue": (modelValue: string) => void wrapper.setProps({ modelValue }),
    },
  });
  return {
    wrapper,
    type: async (text: string, wait = 300) => {
      await wrapper.find("input").setValue(text);
      await vi.advanceTimersByTimeAsync(wait);
    },
    answer: async (query: string, authors: string[], more = false) => {
      answers.get(query)?.(json({ authors, more }));
      for (let i = 0; i < 5; i++) await new Promise((resolve) => setImmediate(resolve));
    },
    names: () => wrapper.findAll("li").map((item) => item.text()),
  };
}

it("asks when the typing pauses and drops late answers", async () => {
  const { type, answer, names } = field();
  await type("Ad", 100);
  await type("Ada");
  await type("Adam");
  expect([...answers.keys()]).toEqual(["Ada", "Adam"]);
  await answer("Adam", ["Adam Smith"]);
  await answer("Ada", ["Ada Bell"]);
  expect(names()).toEqual(["Adam Smith"]);
});

it("takes the chosen name and closes the list", async () => {
  const { wrapper, type, answer, names } = field();
  await type("Ad");
  await answer("Ad", ["Ada Bell", "Adam Smith"], true);
  expect(wrapper.text()).toContain("And more");
  await wrapper.findAll("li button")[1].trigger("click");
  expect(wrapper.props("modelValue")).toBe("Adam Smith");
  expect(names()).toEqual([]);
});

it("says when there is none, and nothing when the field is emptied", async () => {
  const { wrapper, type, answer } = field();
  await type("Zz");
  await answer("Zz", []);
  expect(wrapper.text()).toContain("No known author");
  await type("");
  expect(wrapper.text()).toBe("Author");
});
