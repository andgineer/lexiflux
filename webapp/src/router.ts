import { createRouter, createWebHistory } from "vue-router";
import { send } from "./api";
import LibraryView from "./views/LibraryView.vue";

export const router = createRouter({
  history: createWebHistory("/"),
  routes: [
    { path: "/", component: LibraryView },
    { path: "/library", component: LibraryView },
    { path: "/library/add", component: () => import("./views/AddBookView.vue") },
    { path: "/library/edit/:id(\\d+)", component: () => import("./views/EditBookView.vue") },
    { path: "/library/my-language", component: () => import("./views/MyLanguageView.vue") },
    { path: "/reader", component: () => import("./views/ReaderView.vue") },
  ],
});

const TRY_AGAIN_MS = 5_000;
const REOPENED_KEY = "lexiflux-reopened";

let navigations = 0;
router.beforeEach(() => void navigations++);

/**
 * The code of a screen did not come. A browser may remember that and never ask for it again on
 * this page, so the app is loaded anew, once the server gives the code.
 */
router.onError(async (_err, { fullPath }) => {
  const navigation = navigations;
  if (Date.now() - Number(sessionStorage.getItem(REOPENED_KEY)) < 2 * TRY_AGAIN_MS) await pause();
  while (!(await codeComes())) await pause();
  // The reader went elsewhere meanwhile.
  if (navigation !== navigations) return;
  sessionStorage.setItem(REOPENED_KEY, String(Date.now()));
  history.replaceState(history.state, "", fullPath);
  location.reload();
});

/** Safari repeats a failed answer even after a reload, unless the file was fetched meanwhile. */
async function codeComes(): Promise<boolean> {
  const files = document.querySelectorAll<HTMLLinkElement>('link[rel="modulepreload"]');
  const urls = [location.href, ...Array.from(files, ({ href }) => href)];
  const answers = await Promise.all(urls.map((url) => send(url, { cache: "reload" }).catch(() => null)));
  return answers.every((answer) => answer?.ok);
}

const pause = () => new Promise((resolve) => setTimeout(resolve, TRY_AGAIN_MS));
