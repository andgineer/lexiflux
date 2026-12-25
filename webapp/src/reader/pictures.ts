/** The html with its own pictures not loading yet: they come from the device where it has them. */
export function withoutPictures(html: string): string {
  if (!html.includes("<img")) return html;
  const holder = document.createElement("template");
  holder.innerHTML = html;
  for (const img of holder.content.querySelectorAll("img")) {
    const src = img.getAttribute("src");
    if (!src?.startsWith("/book/")) continue;
    img.dataset.src = src;
    img.removeAttribute("src");
  }
  return holder.innerHTML;
}

/** The pictures of one page at a time. */
export class Pictures {
  readonly #get: (src: string, signal: AbortSignal) => Promise<Blob>;
  #page = new AbortController();
  #urls: string[] = [];

  constructor(get: (src: string, signal: AbortSignal) => Promise<Blob>) {
    this.#get = get;
  }

  show(root: HTMLElement): void {
    this.drop();
    this.#page = new AbortController();
    const { signal } = this.#page;
    for (const img of root.querySelectorAll<HTMLImageElement>("img[data-src]"))
      void this.#get(img.dataset.src as string, signal)
        .then((picture) => {
          if (signal.aborted) return;
          const url = URL.createObjectURL(picture);
          this.#urls.push(url);
          img.src = url;
        })
        // Its place shows the text the book has for it.
        .catch(() => {});
  }

  drop(): void {
    this.#page.abort();
    for (const url of this.#urls) URL.revokeObjectURL(url);
    this.#urls = [];
  }
}
