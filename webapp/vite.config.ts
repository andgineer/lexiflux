import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";
import { VitePWA } from "vite-plugin-pwa";

const BASE = "/static/lexiflux/app/";

export default defineConfig({
  base: BASE,
  plugins: [
    vue(),
    VitePWA({
      strategies: "injectManifest",
      srcDir: "src",
      filename: "sw.ts",
      injectRegister: false,
      injectManifest: {
        globPatterns: ["**/*.{js,css,html}"],
        // The worker is served from the root of the site, the build is not.
        modifyURLPrefix: { "": BASE },
      },
      manifest: {
        name: "Lexiflux",
        short_name: "Lexiflux",
        id: "/",
        start_url: "/",
        scope: "/",
        display: "standalone",
        theme_color: "#F5F7F8",
        background_color: "#F5F7F8",
        icons: [192, 512].map((size) => ({
          src: `/static/android-chrome-${size}x${size}.png`,
          sizes: `${size}x${size}`,
          type: "image/png",
        })),
      },
    }),
  ],
  build: {
    outDir: "../lexiflux/static/lexiflux/app",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: Object.fromEntries(
      ["/api", "/accounts", "/book", "/library/", "/page", "/reader", "/static/android"].map(
        (path) => [path, "http://127.0.0.1:8001"],
      ),
    ),
  },
});
