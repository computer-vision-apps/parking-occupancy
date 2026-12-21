import { createRequire } from "node:module"
import { fileURLToPath } from "node:url"
import { test, expect } from "@playwright/test"

const require = createRequire(import.meta.url)
const axePath = require.resolve("axe-core/axe.min.js")
const catalogPath = "/api/v1/lots/demo/catalog"
const paused = "Uploads are paused until this app confirms how your media will be handled."

/** Record every request that would move media off the page. */
function watchUploads(page) {
  const sent = []
  page.on("request", request => {
    if (request.method() === "POST" && request.url().includes("/api/v1/lots/demo/uploads")) sent.push(request.url())
  })
  return sent
}

/** Serve the real catalog, optionally failed, delayed, malformed or rewritten. */
async function controlCatalog(page, initial = {}) {
  const control = { fail: false, body: null, patch: {}, hold: null, ...initial }
  await page.route(catalogPath, async route => {
    if (control.hold) await control.hold
    if (control.fail) return route.fulfill({ status: 503, json: { code: "database_unavailable" } })
    if (control.body !== null) return route.fulfill({ contentType: "application/json", body: control.body })
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), ...control.patch } })
  })
  return control
}

const picker = page => page.getByLabel("Choose media files")
const submit = page => page.getByRole("button", { name: "Upload & inspect" })
const notice = page => page.getByRole("region", { name: "Public demo notice" })
const demo = { mode: "demo", demoTtlMinutes: 15 }
const uploaded = page => page.getByText("Loaded uploaded media (480 × 280, 1 frames).")
// The bundled synthetic empty-lot frame: an approved fixture, never private media.
const file = fileURLToPath(new URL("../../assets/samples/three-bay-ref.png", import.meta.url))

async function expectNoAxeViolations(page) {
  const source = await import("node:fs/promises").then(fs => fs.readFile(axePath, "utf-8"))
  await page.evaluate(source)
  const violations = await page.evaluate(async () => (await window.axe.run({
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"] },
  })).violations.map(({ id, nodes }) => ({ id, targets: nodes.flatMap(node => node.target) })))
  expect(violations).toEqual([])
}

async function expectNoSidewaysScroll(page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    await page.evaluate(() => window.innerWidth))
}

test("a failed reload pauses uploads; the notice returns before any transfer", async ({ page }) => {
  const sent = watchUploads(page)
  const catalog = await controlCatalog(page, { patch: demo })
  await page.goto("/")
  await expect(notice(page)).toContainText("do not upload private images")
  catalog.fail = true
  await page.reload()
  await expect(page.getByRole("alert").filter({ hasText: "could not be loaded" })).toBeVisible()
  await expect(picker(page)).toBeDisabled()
  await expect(submit(page)).toBeDisabled()
  await expect(page.getByText(paused)).toBeVisible()
  await expect(notice(page)).toHaveCount(0)
  // Nothing about a source is claimed when no source was received.
  await expect(page.getByText("Synthetic source")).toHaveCount(0)
  expect(sent).toHaveLength(0)
  await expectNoAxeViolations(page)
  await expectNoSidewaysScroll(page)

  catalog.fail = false
  await page.getByRole("button", { name: "Retry" }).focus()
  await page.keyboard.press("Enter")
  await expect(notice(page)).toContainText("deleted within 15 minutes")
  await expect(picker(page)).toBeEnabled()
  await expect(page.getByLabel("Source clip")).toBeFocused()
  expect(sent).toHaveLength(0)
  await picker(page).setInputFiles(file)
  await submit(page).focus()
  await page.keyboard.press("Enter")
  await expect(uploaded(page)).toBeVisible()
  expect(sent).toHaveLength(1)
})

test("uploads stay paused while the catalog is still loading", async ({ page }) => {
  const sent = watchUploads(page)
  let release
  const catalog = await controlCatalog(page, { patch: demo, hold: new Promise(resolve => { release = resolve }) })
  await page.goto("/")
  await expect(page.getByText("Checking how uploads are handled…")).toBeVisible()
  await expect(picker(page)).toBeDisabled()
  await expect(submit(page)).toBeDisabled()
  catalog.hold = null
  release()
  await expect(notice(page)).toBeVisible()
  await expect(picker(page)).toBeEnabled()
  expect(sent).toHaveLength(0)
})

for (const [label, body] of [
  ["not JSON", "<!doctype html>"],
  ["without a mode", JSON.stringify({ models: ["reference-v1"], sources: [] })],
  ["with an unknown mode", JSON.stringify({ mode: "public", demoTtlMinutes: 15, models: [], sources: [] })],
  ["demo without a retention time", JSON.stringify({ mode: "demo", models: [], sources: [] })],
]) {
  test("a catalog " + label + " is refused and uploads stay paused", async ({ page }) => {
    const sent = watchUploads(page)
    const catalog = await controlCatalog(page, { body })
    await page.goto("/")
    await expect(page.getByRole("alert").filter({ hasText: "could not be loaded" })).toBeVisible()
    await expect(picker(page)).toBeDisabled()
    await expect(submit(page)).toBeDisabled()
    await expect(page.getByRole("button", { name: "Retry" })).toBeVisible()
    expect(sent).toHaveLength(0)
    catalog.body = null
    await page.getByRole("button", { name: "Retry" }).click()
    await expect(picker(page)).toBeEnabled()
    await expect(page.getByRole("heading", { name: "Fixed-camera view" })).toBeVisible()
  })
}

test("a mode change before submit shows the new notice and sends nothing until asked again", async ({ page }) => {
  const sent = watchUploads(page)
  const catalog = await controlCatalog(page)
  await page.goto("/")
  await expect(page.getByText("Uploads are saved on this computer")).toBeVisible()
  await picker(page).setInputFiles(file)
  catalog.patch = demo
  await submit(page).click()
  await expect(notice(page)).toContainText("deleted within 15 minutes")
  await expect(page.getByRole("alert").filter({ hasText: "Upload handling changed" })).toBeVisible()
  expect(sent).toHaveLength(0)
  await submit(page).click()
  await expect(uploaded(page)).toBeVisible()
  expect(sent).toHaveLength(1)
})

test("a failed re-check keeps the chosen file and sample work, and sends nothing", async ({ page }) => {
  const sent = watchUploads(page)
  const catalog = await controlCatalog(page, { patch: demo })
  await page.goto("/")
  await picker(page).setInputFiles(file)
  catalog.fail = true
  await submit(page).click()
  await expect(page.getByText(paused)).toBeVisible()
  await expect(submit(page)).toBeDisabled()
  await expect(notice(page)).toBeVisible()
  await expect(page.getByRole("heading", { name: "Fixed-camera view" })).toBeVisible()
  expect(await picker(page).evaluate(input => input.files.length)).toBe(1)
  expect(sent).toHaveLength(0)
  catalog.fail = false
  await page.getByRole("button", { name: "Check upload handling again" }).click()
  await expect(submit(page)).toBeEnabled()
  await expect(picker(page)).toBeFocused()
  expect(sent).toHaveLength(0)
  await submit(page).click()
  await expect(uploaded(page)).toBeVisible()
  expect(sent).toHaveLength(1)
})

test("a late upload check cannot authorize transfer under an older notice", async ({ page }) => {
  const sent = watchUploads(page)
  const referenceOnly = { models: ["reference-v1"] }
  await controlCatalog(page, { patch: referenceOnly })
  await page.goto("/")
  await page.getByLabel("Source clip").selectOption("pklot-ufpr04-sunny")
  await expect(page.getByText("Uploads are saved on this computer")).toBeVisible()
  await picker(page).setInputFiles(file)

  let release
  let uploadCheckStarted
  const held = new Promise(resolve => { release = resolve })
  const started = new Promise(resolve => { uploadCheckStarted = resolve })
  await page.route(catalogPath, async route => {
    const response = await route.fetch()
    const json = { ...(await response.json()), ...referenceOnly }
    uploadCheckStarted()
    await held
    await route.fulfill({ response, json })
  }, { times: 1 })

  await submit(page).click()
  await started
  await controlCatalog(page, { patch: { ...referenceOnly, ...demo } })
  await page.getByRole("button", { name: "Check model availability again" }).click()
  await expect(notice(page)).toBeVisible()
  release()
  await expect(submit(page)).toBeEnabled()
  expect(sent).toHaveLength(0)
  expect(await picker(page).evaluate(input => input.files.length)).toBe(1)
  await submit(page).click()
  await expect(uploaded(page)).toBeVisible()
  expect(sent).toHaveLength(1)
})

test("submitting with no file says what to choose and sends nothing", async ({ page }) => {
  const sent = watchUploads(page)
  await page.goto("/")
  await expect(picker(page)).toBeEnabled()
  await submit(page).click()
  await expect(page.getByRole("alert").filter({ hasText: "Choose a photo, a clip or a set of photos" })).toBeVisible()
  await expect(picker(page)).toBeFocused()
  await expect(picker(page)).toHaveAttribute("aria-invalid", "true")
  await picker(page).setInputFiles(file)
  await expect(page.getByText("Choose a photo, a clip or a set of photos")).toHaveCount(0)
  expect(sent).toHaveLength(0)
})

test("missing trained models are explained before any transfer", async ({ page }) => {
  const sent = watchUploads(page)
  const trained = { models: ["reference-v1", "cnn-mobilenetv3-v1"] }
  const catalog = await controlCatalog(page, { patch: trained })
  await page.goto("/")
  await expect(picker(page)).toBeEnabled()
  const explanation = page.getByText("No trained model is installed")
  await expect(explanation).toHaveCount(0)
  await picker(page).setInputFiles(file)
  catalog.patch = { models: ["reference-v1"] }
  await submit(page).click()
  await expect(explanation).toBeVisible()
  await expect(page.getByRole("alert").filter({ hasText: "Upload handling changed" })).toBeVisible()
  expect(sent).toHaveLength(0)
  await page.reload()
  await expect(explanation).toBeVisible()
  catalog.patch = trained
  await page.getByRole("button", { name: "Check for models again" }).click()
  await expect(picker(page)).toBeEnabled()
  await expect(explanation).toHaveCount(0)
  expect(sent).toHaveLength(0)
})

test("an upload is kept on this computer until it is removed", async ({ page }) => {
  await page.goto("/")
  await expect(page.getByText("Uploads are saved on this computer")).toBeVisible()
  await picker(page).setInputFiles(file)
  await submit(page).click()
  await expect(uploaded(page)).toBeVisible()
  const source = page.getByLabel("Source clip")
  const id = await source.inputValue()
  expect(id).toMatch(/^upload-[0-9a-f]{12}$/)
  await page.reload()
  await source.selectOption(id)
  const remove = page.getByRole("button", { name: "Remove this upload" })
  await remove.click()
  await page.getByRole("button", { name: "Keep it" }).click()
  await expect(remove).toBeFocused()
  await expect(source).toHaveValue(id)
  await remove.press("Enter")
  await page.getByRole("button", { name: "Remove permanently" }).press("Enter")
  await expect(page.getByText("The upload was removed from this computer.")).toBeVisible()
  await expect(source).toBeFocused()
  await expect(source.locator("option[value='" + id + "']")).toHaveCount(0)
  await page.reload()
  await expect(source.locator("option[value='" + id + "']")).toHaveCount(0)
  await expectNoSidewaysScroll(page)
  await expectNoAxeViolations(page)
})

test("an upload that is gone from the server is dropped, not reported as an outage", async ({ page }) => {
  await page.goto("/")
  await picker(page).setInputFiles(file)
  await submit(page).click()
  await expect(uploaded(page)).toBeVisible()
  await expect(page.getByRole("heading", { name: "Fixed-camera view" })).toBeVisible()
  const source = page.getByLabel("Source clip")
  const id = await source.inputValue()
  // The same response an expired demo upload gets: the server no longer has it.
  // Retried because a preview frame still loading holds the single processing slot (429 processing_busy).
  await expect.poll(async () => (await page.request.delete("/api/v1/lots/demo/uploads/" + id)).status()).toBe(200)
  await expect(page.getByText("That upload is no longer on the server")).toBeVisible()
  await expect(source.locator("option[value='" + id + "']")).toHaveCount(0)
  await expect(page.getByText("The local parking service is unavailable.")).toHaveCount(0)
  await expect(page.getByRole("heading", { name: "Fixed-camera view" })).toBeVisible()
})

test("a one minute retention time is worded as one minute", async ({ page }) => {
  await controlCatalog(page, { patch: { mode: "demo", demoTtlMinutes: 1 } })
  await page.goto("/")
  await expect(notice(page)).toContainText("deleted within 1 minute.")
  await expect(page.getByText("within 1 minute, or sooner")).toBeVisible()
})
