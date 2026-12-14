// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

import { readFileSync } from "node:fs";
import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const packageJson = JSON.parse(
  readFileSync(new URL("./package.json", import.meta.url), "utf-8")
) as { version?: string };
const appVersion = typeof packageJson.version === "string" ? packageJson.version : "";

export default defineConfig(({ mode }) => {
  // Load every variable (not just VITE_*) from the shell and .env files so dev-server settings
  // stay out of the client bundle. See frontend/.env.example and docs/configuration.md.
  const env = loadEnv(mode, process.cwd(), "");
  const port = Number(env.SONGFILM_UI_PORT || 5173);
  const apiProxyTarget = env.SONGFILM_API_PROXY_TARGET || "http://127.0.0.1:8000";

  return {
    plugins: [react(), tailwindcss()],
    define: {
      __APP_VERSION__: JSON.stringify(appVersion),
    },
    server: {
      port,
      proxy: {
        "/api": {
          target: apiProxyTarget,
          changeOrigin: true,
        },
      },
    },
  };
});
