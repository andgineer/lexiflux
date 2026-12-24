import { createPinia } from "pinia";
import { createApp } from "vue";
import App from "./App.vue";
import "./assets/base.css";
import { router } from "./router";

createApp(App).use(createPinia()).use(router).mount("#app");

// Absent on plain http, except on localhost: there the app works only with a connection.
if (import.meta.env.PROD) void navigator.serviceWorker?.register("/sw.js").catch(() => {});
