import { defineConfig, devices } from '@playwright/test';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const frontend = fileURLToPath(new URL('.', import.meta.url));
const api = 'http://127.0.0.1:8000';
const web = 'http://127.0.0.1:5173';
const externalWeb = process.env.SIYAR_E2E_URL;
const cliSpecs = process.argv.slice(2).filter((arg) => !arg.startsWith('-') && /\.spec\.[cm]?[jt]s$/i.test(arg));
const onlyProductionAuth = cliSpecs.length > 0 && cliSpecs.every((arg) => /(^|[\\/])production-auth\.spec\.ts$/i.test(arg));
const skipWebServer = Boolean(externalWeb) || process.env.SIYAR_E2E_SKIP_WEBSERVER === '1' || onlyProductionAuth;
const python = process.env.SIYAR_E2E_PYTHON || 'python';

// Source-backed tests read the library. Review decisions use separate fixtures.
export default defineConfig({
  testDir: './e2e',
  outputDir: path.join(os.tmpdir(), 'siyar-playwright-results'),
  fullyParallel: false,
  workers: 1,
  timeout: 45_000,
  expect: { timeout: 12_000 },
  reporter: 'list',
  webServer: skipWebServer ? undefined : [
    {
      command: `"${python}" -m uvicorn backend.app:app --host 127.0.0.1 --port 8000`,
      cwd: fileURLToPath(new URL('..', import.meta.url)),
      url: `${api}/api/live`,
      env: { SIYAR_MODE: 'local' },
      reuseExistingServer: !process.env.CI,
    },
    {
      command: 'npm run dev -- --port 5173 --strictPort',
      cwd: frontend,
      url: web,
      env: { VITE_API_TARGET: api },
      reuseExistingServer: !process.env.CI,
    },
  ],
  use: {
    baseURL: externalWeb || web,
    viewport: { width: 1440, height: 1000 },
    reducedMotion: 'reduce',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 1000 } } }],
});
