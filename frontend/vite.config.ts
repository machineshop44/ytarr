import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The repo VERSION file is the single source of truth for the app version.
const version = readFileSync(fileURLToPath(new URL("../VERSION", import.meta.url)), "utf8")
  .trim()
  .split(/\r?\n/)[0]
  .trim();

export default defineConfig({
  plugins: [
    react(),
    {
      name: "ytarr-version",
      transformIndexHtml: (html) => html.replaceAll("%YTARR_VERSION%", version),
    },
  ],
  define: {
    __YTARR_VERSION__: JSON.stringify(version),
  },
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8199",
    },
  },
});
