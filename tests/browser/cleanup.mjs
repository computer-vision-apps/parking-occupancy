import { rm } from "node:fs/promises"

export default async function cleanup() {
  const profile = process.env.CV04_BROWSER_TEST_PROFILE
  if (!/^test-browser-[a-f0-9-]{36}$/.test(profile ?? "")) return
  // Only this run's own database and uploads; the folder name carries the run's random ID.
  await rm(new URL("../../.parking/browser-test/" + profile, import.meta.url), {
    recursive: true, force: true, maxRetries: 10, retryDelay: 200,
  })
}
