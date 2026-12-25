import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Pictures, withoutPictures } from "../../src/reader/pictures";
import { flush } from "../support/textPage";

let page: HTMLElement;
let urls: number;

beforeEach(() => {
  page = document.createElement("div");
  urls = 0;
  vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:${++urls}`);
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
});

afterEach(() => vi.restoreAllMocks());

const sources = () => [...page.querySelectorAll("img")].map((img) => img.getAttribute("src"));
const PAGE = '<img src="/book/a/1.png" alt="A map"><p>text</p><img src="/book/a/2.png">';

test("the pictures of the book wait for the device, others are left alone", () => {
  page.innerHTML = withoutPictures(`${PAGE}<img src="data:image/gif;base64,R0"><img>`);
  expect(sources()).toEqual([null, null, "data:image/gif;base64,R0", null]);
  expect(page.querySelector("img")?.alt).toBe("A map");
  expect(withoutPictures("<p>no pictures</p>")).toBe("<p>no pictures</p>");
});

test("each is shown when it is there; one that cannot be had is not", async () => {
  page.innerHTML = withoutPictures(PAGE);
  const get = async (src: string) => {
    if (src.includes("1")) throw new Error("no such picture");
    return new Blob(["2"]);
  };
  new Pictures(get).show(page);
  await flush();
  expect(sources()).toEqual([null, "blob:1"]);
});

test("another page frees the pictures of the last one and drops its late ones", async () => {
  const answers: ((picture: Blob) => void)[] = [];
  const pictures = new Pictures(() => new Promise((settle) => answers.push(settle)));
  page.innerHTML = withoutPictures(PAGE);
  pictures.show(page);
  answers[0](new Blob(["1"]));
  await flush();
  pictures.drop();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:1");
  answers[1](new Blob(["2"]));
  await flush();
  expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
});
