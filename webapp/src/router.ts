import { createRouter, createWebHistory } from "vue-router";
import LibraryView from "./views/LibraryView.vue";

export const router = createRouter({
  history: createWebHistory("/"),
  routes: [
    { path: "/", component: LibraryView },
    { path: "/library", component: LibraryView },
    { path: "/reader", component: () => import("./views/ReaderView.vue") },
  ],
});
