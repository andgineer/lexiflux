import vue from "@vitejs/plugin-vue";
import AllureReporter from "allure-vitest/reporter";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [vue()],
  test: {
    environment: "happy-dom",
    setupFiles: ["allure-vitest/setup"],
    reporters: ["verbose", new AllureReporter({ resultsDir: "../allure-results" })],
  },
});
