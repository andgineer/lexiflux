import type { Translate } from "./translate";

/**
 * A finished tap or selection in the text: closes the popup under it, or opens one. True when a
 * popup was closed: the click that follows is then of no concern to a link around it.
 */
export function handleMouseUp(
  event: MouseEvent,
  translate: Pick<Translate, "hide" | "select">,
): boolean {
  const target = event.target as Element;
  const popup = target.closest<HTMLElement>(".translation-span");
  if (popup) {
    // A link in the popup's own text (e.g. a translator error) must survive until its click fires;
    // a book link wrapping the popup must not block hiding it.
    const onLink = target.closest(".translation-text a") !== null;
    if (!onLink) translate.hide(popup);
    return !onLink;
  }
  const range = selectedRange() ?? wordRange(target);
  if (range) translate.select(range);
  return false;
}

export interface Links {
  /** A link inside the book. */
  follow(href: string): void;
  /** A link to another site. */
  openOutside(url: string): void;
}

export function handleClick(event: MouseEvent, links: Links): void {
  const target = event.target as Element;
  const link = target.closest("a, area");
  if (!link || target.closest(".translation-text")) return;
  const inside = link.getAttribute("data-href");
  const url = outsideUrl(link);
  if (inside !== null || url) event.preventDefault();
  // Taps on a popup close it, and a selection that ends on a link is for translating.
  if (target.closest(".translation-span") || selectedRange()) return;
  if (inside !== null) links.follow(inside);
  else if (url) links.openOutside(url);
}

/** Where a link to another site leads; of a drawing it is in an attribute of its own. */
function outsideUrl(link: Element): string | null {
  const href = link.getAttribute("href") ?? link.getAttribute("xlink:href");
  if (href === null || !URL.canParse(href, location.href)) return null;
  const { protocol, origin, href: url } = new URL(href, location.href);
  return /^https?:$/.test(protocol) && origin !== location.origin ? url : null;
}

function selectedRange(): Range | null {
  const selection = window.getSelection();
  if (!selection?.rangeCount) return null;
  const range = selection.getRangeAt(0);
  return range.collapsed ? null : range;
}

/** The tapped word; a link leads somewhere instead. */
function wordRange(target: Element): Range | null {
  const word = target.closest(".word");
  if (!word || word.closest("a[href]")) return null;
  const range = document.createRange();
  range.selectNodeContents(word);
  return range;
}
