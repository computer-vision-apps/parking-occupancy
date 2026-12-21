import { defineConfig } from "@playwright/test"
import { parkingConfig } from "./tests/browser/config.mjs"

// Default profile, as in CI: no trained model weights.
export default defineConfig({ ...parkingConfig("missing"), testDir: "tests/browser", outputDir: "test-results",
  globalTeardown: "./tests/browser/cleanup.mjs" })
