import { ref } from "vue";
import { createRouter, createWebHistory } from "vue-router";
import { send } from "./api";
import LibraryView from "./views/LibraryView.vue";

type SettingsScreen = keyof typeof import("./settings/settings");

/** All of them come in one file, which is not saved on the device. */
const settings = (name: SettingsScreen) => () => {
  const screen = import("./settings/settings").then((all) => all[name]);
  // The router asks for a screen and its frame at once, and handles only the first failure.
  screen.catch(() => {});
  return screen;
};

export const router = createRouter({
  history: createWebHistory("/"),
  routes: [
    { path: "/", component: LibraryView },
    { path: "/library", component: LibraryView },
    { path: "/library/add", component: () => import("./views/AddBookView.vue") },
    { path: "/library/edit/:id(\\d+)", component: () => import("./views/EditBookView.vue") },
    { path: "/library/my-language", component: () => import("./views/MyLanguageView.vue") },
    { path: "/reader", component: () => import("./views/ReaderView.vue") },
    { path: "/library/calibre", component: LibraryView },
    { path: "/calibre", redirect: "/library/calibre" },
    { path: "/export", component: settings("ExportView"), meta: { mainMenu: true } },
    { path: "/about", component: settings("AboutView"), meta: { mainMenu: true } },
    {
      path: "/settings",
      component: settings("SettingsLayout"),
      children: [
        { path: "", component: settings("MenuView") },
        { path: "language", component: settings("AnotherLanguageView") },
        { path: "language/:code", component: settings("LanguageView") },
        { path: "language/:code/popup", component: settings("ArticleView") },
        { path: "language/:code/article/:id(new|\\d+)", component: settings("ArticleView") },
        { path: "ai-keys", component: settings("KeysView") },
        { path: "anki", component: settings("AnkiView") },
        { path: "export", redirect: "/export" },
        { path: "about", redirect: "/about" },
        { path: ":unknown(.*)", redirect: "/settings" },
      ],
    },
  ],
});

/** The code of the screen that should open has not come yet. */
export const waitingForScreen = ref(false);

const TRY_AGAIN_MS = 5_000;
const REOPENED_KEY = "lexiflux-reopened";

let navigations = 0;
router.beforeEach(() => {
  navigations++;
  waitingForScreen.value = false;
});

/**
 * The code of a screen did not come. A browser may remember that and never ask for it again on
 * this page, so the app is loaded anew, once the server answers.
 */
router.onError(async (_err, { fullPath }) => {
  const navigation = navigations;
  const waits = async () => {
    waitingForScreen.value = navigation === navigations;
    await pause();
  };
  if (Date.now() - Number(sessionStorage.getItem(REOPENED_KEY)) < 2 * TRY_AGAIN_MS) await waits();
  while (navigation === navigations && !(await codeComes())) await waits();
  // The reader went elsewhere meanwhile.
  if (navigation !== navigations) return;
  sessionStorage.setItem(REOPENED_KEY, String(Date.now()));
  history.replaceState(history.state, "", fullPath);
  location.reload();
});

/**
 * Safari repeats a failed answer even after a reload, unless the file was fetched meanwhile. A file
 * that is gone belongs to an older version of the app: the page loaded anew asks for the new one.
 */
async function codeComes(): Promise<boolean> {
  const files = document.querySelectorAll<HTMLLinkElement>('link[rel="modulepreload"]');
  const urls = [location.href, ...Array.from(files, ({ href }) => href)];
  const answers = await Promise.all(urls.map((url) => send(url, { cache: "reload" }).catch(() => null)));
  return answers.every((answer) => answer?.ok || answer?.status === 404);
}

const pause = () => new Promise((resolve) => setTimeout(resolve, TRY_AGAIN_MS));
