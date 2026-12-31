import { createHandlerBoundToURL, precacheAndRoute } from "workbox-precaching";
import { NavigationRoute, registerRoute } from "workbox-routing";
import { sendPlaces } from "./places/background";

interface SyncEvent extends Event {
  tag: string;
  waitUntil(promise: Promise<unknown>): void;
}

declare const self: { __WB_MANIFEST: { url: string; revision: string | null }[] };

// A new version waits until every tab of the old one is closed.
precacheAndRoute(
  // The build adds the web manifest without its folder; one missing file stops the installation.
  self.__WB_MANIFEST.filter(({ url }) => url.startsWith(import.meta.env.BASE_URL)),
);

const APP = createHandlerBoundToURL(`${import.meta.env.BASE_URL}index.html`);
const SCREENS = [/^\/(library(\/(calibre|add|edit\/\d+|my-language))?|calibre|reader)?(\?|$)/];
registerRoute(new NavigationRoute(APP, { allowlist: SCREENS }));
// Their code is not saved, so the newest page asks for them. Without a connection the saved one
// says so and waits for it. Everything else, the API too, goes to the network.
registerRoute(
  new NavigationRoute((options) => fetch(options.request).catch(() => APP(options)), {
    allowlist: [/^\/(settings|export|about)(\/|\?|$)/],
  }),
);

addEventListener("sync", (event) => {
  (event as SyncEvent).waitUntil(sendPlaces((event as SyncEvent).tag));
});
