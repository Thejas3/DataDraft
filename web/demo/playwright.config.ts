import path from "node:path";
import { defineConfig } from "@playwright/test";
import base from "../playwright.config";

const web = path.join(__dirname, "..");
const servers = Array.isArray(base.webServer) ? base.webServer : [base.webServer!];

// Records the README GIF's frames (npm run demo): the E2E's seeded servers, one
// desktop browser. Then: python ../scripts/make_gif.py demo/frames ../docs/demo.gif
export default defineConfig({
  ...base,
  testDir: ".",
  reporter: "list",
  // the E2E's server commands are relative to web/
  webServer: servers.map((s) => ({ ...s, cwd: web, env: { ...s.env, DATADRAFT_DEMO: "1" } })),
  projects: [
    {
      name: "demo",
      use: { browserName: "chromium", viewport: { width: 1200, height: 760 }, deviceScaleFactor: 1 },
    },
  ],
});
