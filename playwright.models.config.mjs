import { defineConfig } from "@playwright/test"
import { parkingConfig } from "./tests/browser/config.mjs"

// Installed-model profile: needs verified weights in .parking/models or PARKING_MODELS_DIR.
export default defineConfig({ ...parkingConfig("installed"), testDir: "tests/browser", outputDir: "test-results",
  globalTeardown: "./tests/browser/cleanup.mjs" })
