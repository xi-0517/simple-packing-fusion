import { defineConfig } from '@playwright/test'

/**
 * Browser tests against the running single-port application.
 *
 * No `webServer` entry on purpose: the app is started the same way the operator starts it
 * (the isolated launcher on 127.0.0.1:8012; port 8000 is the protected production baseline), so the tests exercise the real served bundle rather
 * than a dev server. Run them with `npm run e2e` while the app is up.
 *
 * Workers are pinned to 1 because the workbench talks to one shared SQLite database; a
 * parallel run would interleave writes and produce failures that say nothing about the UI.
 */
export default defineConfig({
  testDir: './e2e',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  // Playwright wipes its output directory at start.  Keeping that wipe inside a
  // subdirectory means a run no longer deletes the exported workbooks and
  // screenshots the specs wrote for inspection.
  outputDir: 'e2e-results/.runs',
  use: {
    // `PW_BASE_URL` lets a spec run against a second instance on another port
    // (a fresh build on 8010 while the operator's app keeps 8000) without
    // editing the config the normal run depends on.
    baseURL: process.env.PW_BASE_URL || 'http://127.0.0.1:8012',
    locale: 'zh-CN',
    viewport: { width: 1440, height: 900 },
    // Optional local browser override (e.g. a machine-installed Chromium build).
    launchOptions: process.env.PW_CHROMIUM_EXECUTABLE
      ? { executablePath: process.env.PW_CHROMIUM_EXECUTABLE }
      : {},
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    actionTimeout: 20_000,
  },
})
