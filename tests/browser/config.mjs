import { randomUUID } from "node:crypto"
import { existsSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { pythonCommand } from "./python-command.mjs"

const edge = "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"

/**
 * Browser-test setup for one of two explicit model configurations.
 * "missing" matches CI: the API is pointed at an empty model folder, whatever this computer has cached.
 * "installed" uses the verified weights in .parking/models (or PARKING_MODELS_DIR) and never downloads any.
 * Tests tagged @models or @no-models run only in the matching configuration.
 */
export function parkingConfig(models) {
  // Workers load this file again; they reuse the profile the main process chose.
  const profile = process.env.CV04_BROWSER_TEST_PROFILE ?? "test-browser-" + randomUUID()
  process.env.CV04_BROWSER_TEST_PROFILE = profile
  const data = fileURLToPath(new URL("../../.parking/browser-test/" + profile, import.meta.url))
  const port = Number(process.env.CV04_TEST_PORT || 18040)
  if (!Number.isInteger(port) || port < 1024 || port > 65535) throw new Error("Invalid browser test port")
  const baseURL = "http://127.0.0.1:" + port
  const otherConfiguration = models === "installed" ? /@no-models\b/ : /@models\b/
  return {
    testMatch: "*.spec.mjs",
    workers: 1,
    timeout: 30000,
    metadata: { models },
    use: { baseURL, browserName: "chromium", launchOptions: {
      executablePath: process.env.CV04_BROWSER || (existsSync(edge) ? edge : undefined),
    }},
    webServer: {
      command: JSON.stringify(pythonCommand()) + " -m uvicorn backend.app:app --host 127.0.0.1 --port " + port
        + " --no-proxy-headers",
      cwd: fileURLToPath(new URL("../../", import.meta.url)),
      env: {
        CV04_PROFILE: profile,
        PARKING_DATA_DIR: data,
        ...(models === "installed" ? {} : { PARKING_MODELS_DIR: data + "/no-models" }),
      },
      url: baseURL + "/health/live",
      reuseExistingServer: false,
      timeout: 15000,
    },
    projects: [
      { name: "desktop", grepInvert: otherConfiguration, use: { viewport: { width: 1440, height: 1020 } } },
      {
        name: "phone-320", grepInvert: [/@desktop/, otherConfiguration],
        use: { viewport: { width: 320, height: 780 }, isMobile: true, hasTouch: true },
      },
    ],
  }
}
