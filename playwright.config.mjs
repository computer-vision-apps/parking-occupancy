import { defineConfig } from "@playwright/test"
import { randomUUID } from "node:crypto"
import { existsSync } from "node:fs"
import { pythonCommand } from "./tests/browser/python-command.mjs"

const profile = "test-browser-" + randomUUID()
const port = Number(process.env.CV04_TEST_PORT || 18040)
if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error("Invalid browser test port")
process.env.CV04_BROWSER_TEST_PROFILE = profile
const baseURL = "http://127.0.0.1:" + port
const edge = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
const python = pythonCommand()

export default defineConfig({
  testDir: "tests/browser",
  workers: 1,
  globalTeardown: "./tests/browser/cleanup.mjs",
  timeout: 30000,
  use: { baseURL, browserName: "chromium", launchOptions: {
    executablePath: process.env.CV04_BROWSER || (existsSync(edge) ? edge : undefined),
  }},
  webServer: {
    command: JSON.stringify(python) + " -m uvicorn backend.app:app --host 127.0.0.1 --port " + port + " --no-proxy-headers",
    env: { CV04_PROFILE: profile },
    url: baseURL + "/health/live",
    reuseExistingServer: false,
    timeout: 15000,
  },
  projects: [
    { name: "desktop", use: { viewport: { width: 1440, height: 1020 } } },
    {
      name: "phone-320", grepInvert: /@desktop/,
      use: { viewport: { width: 320, height: 780 }, isMobile: true, hasTouch: true },
    },
  ],
})
