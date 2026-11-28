import { defineConfig } from '@playwright/test'
export default defineConfig({
  testDir: './e2e',
  workers: 1,
  timeout: 100000,
  use: {
    baseURL: 'http://127.0.0.1:5174',
    headless: true,
    actionTimeout: 10000,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  webServer: [
    {
      command:
        '../../.venv/bin/python -m uvicorn services.api.app:app --app-dir ../.. --host 127.0.0.1 --port 8013',
      url: 'http://127.0.0.1:8013/healthz',
      reuseExistingServer: false,
      timeout: 30000,
    },
    {
      command: 'npm run dev',
      env: {
        GRAFT_CONSOLE_PORT: '5174',
        GRAFT_API_ORIGIN: 'http://127.0.0.1:8013',
      },
      url: 'http://127.0.0.1:5174',
      reuseExistingServer: false,
      timeout: 30000,
    },
  ],
})
