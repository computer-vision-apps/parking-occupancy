import { unlink } from "node:fs/promises"

export default async function cleanup() {
  const profile = process.env.CV04_BROWSER_TEST_PROFILE
  if (!/^test-browser-[a-f0-9-]{36}$/.test(profile ?? "")) return
  await unlink(new URL("../../.parking/" + profile + ".sqlite3", import.meta.url)).catch(error => {
    if (error.code !== "ENOENT") throw error
  })
}
