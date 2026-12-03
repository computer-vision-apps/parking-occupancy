import { Buffer } from "node:buffer"
import { createRequire } from "node:module"
import { test, expect } from "@playwright/test"

const require = createRequire(import.meta.url)
const axePath = require.resolve("axe-core/axe.min.js")
const api = "/api/v1/lots/demo"

async function tabTo(page, locator) {
  for (let i = 0; i < 80; i++) {
    if (await locator.evaluate(element => document.activeElement === element)) return
    await page.keyboard.press("Tab")
  }
  await expect(locator).toBeFocused()
}

test("keyboard calibration, replay, review, and covered feed @desktop", async ({ page, request, baseURL }) => {
  const errors = []
  const foreign = []
  page.on("pageerror", error => { errors.push(error.message); console.log("Page error:", error.stack) })
  page.on("response", res => { if (res.status() >= 400) console.log(res.status(), res.url()) })
  page.on("request", req => {
    if (!req.url().startsWith(baseURL + "/")) foreign.push(req.url())
  })
  await page.goto("/")
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeAttached()
  await page.keyboard.press("Tab")
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused()
  await page.keyboard.press("Enter")
  await expect(page.locator("main")).toBeFocused()
  const coordinate = page.getByRole("spinbutton", { name: "Vertex 1 X" })
  await expect(coordinate).toBeEnabled()
  await tabTo(page, coordinate)
  const original = await coordinate.inputValue()
  await page.keyboard.press("Control+a")
  await page.keyboard.type("0.15")
  await expect(coordinate).toHaveValue("0.15")
  await page.keyboard.press("Control+a")
  await page.keyboard.type(original)
  const save = page.getByRole("button", { name: "Save calibration" })
  await tabTo(page, save)
  await page.keyboard.press("Enter")
  await expect(page.getByRole("status")).toContainText("Calibration saved as revision 1")
  const run = page.getByRole("button", { name: "Run estimate" })
  await run.focus()
  await page.keyboard.press("Enter")
  await expect(page.getByRole("heading", { name: "Evaluation" })).toBeVisible().catch(async error => {
    console.log(await page.locator("body").innerText())
    throw error
  })
  await expect(page.getByText("1 occupied · 1 free · 1 unknown")).toBeVisible()
  const trail = page.getByRole("region", { name: "Occupancy timeline" })
  await expect(trail.locator("tbody tr")).toHaveCount(7)
  const jump = trail.getByRole("button", { name: "Review 2.4 s, bay A" })
  await jump.focus()
  await page.keyboard.press("Enter")
  await expect(page.getByRole("heading", { name: "Fixed-camera view" })).toBeFocused()
  await expect(page.getByRole("slider")).toHaveValue("12")
  await page.getByRole("button", { name: "Record correction" }).click()
  await expect(page.getByText("Review correction recorded.")).toBeVisible()
  await expect(page.getByRole("region", { name: "Ground truth × estimated state" })).toBeVisible()
  await expect(page.locator(".camera img")).toHaveJSProperty("complete", true)
  await expect.poll(() => page.locator(".camera img").evaluate(img => img.naturalWidth)).toBe(480)
  if (process.env.CV04_SCREENSHOT) {
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: "docs/dashboard.png" })
  }
  const source = await import("node:fs/promises").then(fs => fs.readFile(axePath, "utf-8"))
  await page.evaluate(source)
  const violations = await page.evaluate(async () => (await window.axe.run({
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"] },
  })).violations.map(({ id, nodes }) => ({ id, targets: nodes.flatMap(node => node.target) })))
  expect(violations).toEqual([])
  const [runs, current] = await Promise.all([
    request.get(api + "/runs").then(response => response.json()),
    request.get(api + "/occupancy").then(response => response.json()),
  ])
  expect(runs).toHaveLength(1)
  expect(current.free).toBe(1)

  await page.getByLabel("Source clip").selectOption("covered-feed")
  await run.click()
  await expect(page.getByText("0 occupied · 0 free · 3 unknown")).toBeVisible()
  await expect(page.getByText("Observation lost", { exact: true })).toBeVisible()
  expect(errors).toEqual([])
  expect(foreign).toEqual([])
})

test.describe("narrow touch viewport @desktop", () => {
  test.use({ viewport: { width: 320, height: 780 }, isMobile: true, hasTouch: true })

  test("320 pixel reflow, conflict recovery, unsaved draft and offline status", async ({ page, request }) => {
    await page.goto("/")
    page.on("pageerror", error => console.log("Page error:", error.stack))
    await expect(page.getByRole("spinbutton", { name: "Vertex 1 X" })).toBeVisible()
    const sourceId = "test-clean-0"
    await page.getByLabel("Source clip").selectOption(sourceId)
    const coordinate = page.getByRole("spinbutton", { name: "Vertex 1 X" })
    await expect(coordinate).toBeVisible()
    const catalog = await request.get(api + "/catalog").then(response => response.json())
    const spaces = catalog.sources.find(source => source.id === sourceId).suggestedSpaces
    const response = await request.post(api + "/spaces", {
      data: { sourceId, expectedVersion: 0, spaces: spaces.slice(0, 2) },
    })
    expect(response.status()).toBe(200)
    await coordinate.fill("0.17")
    await page.getByLabel("Source clip").selectOption("three-bay")
    await expect(coordinate).not.toHaveValue("0.17")
    await page.getByLabel("Source clip").selectOption(sourceId)
    await expect(coordinate).toHaveValue("0.17")
    await page.getByRole("button", { name: "Save calibration" }).click()
    await expect(page.getByRole("alert")).toContainText("Your draft is still here.")
    await expect(coordinate).toHaveValue("0.17")
    await page.getByRole("button", { name: "Check latest revision" }).click()
    await page.getByRole("button", { name: "Keep draft on revision 1" }).click()
    await expect(coordinate).toHaveValue("0.17")
    await page.getByRole("button", { name: "Save calibration" }).click()
    await expect(page.getByRole("status")).toContainText("Calibration saved as revision 2")
    await page.getByRole("button", { name: "Run estimate" }).click()
    await expect(page.getByRole("heading", { name: "Evaluation" })).toBeVisible()
    await expect(page.getByText("Evaluation labels are available for the sample calibration.")).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
    await page.context().setOffline(true)
    await expect(page.getByText("The local parking service is unavailable. Displayed results are historical.")).toBeVisible()
    await page.context().setOffline(false)
    await expect(page.getByText("Recent replay", { exact: true })).toBeVisible()
  })
})

test("content model failure uses the bundled messages", async ({ page }) => {
  await page.route("/parking-occupancy.model.json", route => route.fulfill({
    contentType: "application/json", body: "{invalid json",
  }))
  await page.goto("/")
  await expect(page).toHaveTitle("Vehicle & Parking Occupancy Vision")
  await expect(page.getByRole("heading", { name: "Demonstration lot" })).toBeVisible()
})

test("upload image, click-draw bay, duplicate, nudge with arrow keys, and run estimate", async ({ page }) => {
  await page.goto("/")
  await expect(page.getByRole("heading", { name: "Upload photo, video, or time-lapse" })).toBeVisible()
  // Generate a minimal valid 120x90 PNG in browser canvas to upload.
  const pngBuffer = await page.evaluate(async () => {
    const c = document.createElement("canvas")
    c.width = 160; c.height = 120
    const ctx = c.getContext("2d")
    ctx.fillStyle = "#566368"; ctx.fillRect(0, 0, 160, 120)
    const blob = await new Promise(resolve => c.toBlob(resolve, "image/png"))
    return Array.from(new Uint8Array(await blob.arrayBuffer()))
  })
  await page.getByLabel("Choose media files").setInputFiles({
    name: "lot.png",
    mimeType: "image/png",
    buffer: Buffer.from(pngBuffer),
  })
  await page.getByRole("button", { name: "Upload & inspect" }).click()
  await expect(page.getByText("Loaded uploaded media (160 × 120, 1 frames)")).toBeVisible()
  await expect(page.getByRole("button", { name: "Draw bay" })).toBeEnabled()
  await page.getByRole("button", { name: "Draw bay" }).click()
  const canvas = page.locator("canvas.interactive")
  await canvas.scrollIntoViewIfNeeded()
  const box = await canvas.boundingBox()
  expect(box).not.toBeNull()
  await canvas.click({ position: { x: box.width * 0.1, y: box.height * 0.2 } })
  await canvas.click({ position: { x: box.width * 0.35, y: box.height * 0.2 } })
  await canvas.click({ position: { x: box.width * 0.35, y: box.height * 0.75 } })
  await canvas.click({ position: { x: box.width * 0.1, y: box.height * 0.75 } })
  await canvas.focus()
  await page.keyboard.press("Enter")
  await expect(page.getByLabel("Bay ID")).toHaveValue("A")
  await page.getByRole("button", { name: "Duplicate bay" }).click()
  await expect(page.getByLabel("Bay ID")).toHaveValue("B")
  await canvas.focus()
  await page.keyboard.press("ArrowRight")
  await page.getByRole("button", { name: "Save calibration" }).click()
  await expect(page.getByText("Calibration saved as revision 1.")).toBeVisible()
  await page.getByRole("button", { name: "Run estimate" }).click()
  await expect(page.getByText("Reviewing a stored replay")).toBeVisible()
  const realBtn = page.getByRole("button", { name: "Real test split (PKLot)" })
  await expect(realBtn).toHaveAttribute("aria-pressed", "true")
  await expect(page.getByRole("region", { name: "Real-lot model comparison" })).toBeVisible()
  const galleryImg = page.locator(".failure-card img").first()
  await galleryImg.scrollIntoViewIfNeeded()
  await expect(galleryImg).toHaveJSProperty("complete", true)
  await expect.poll(() => galleryImg.evaluate(img => img.naturalWidth)).toBe(640)
  await page.getByRole("button", { name: /Synthetic video timing/ }).click()
  await expect(page.getByText("Synthetic clips use 480 × 280 procedural 3-bay video")).toBeVisible()
  await realBtn.click()
  const axeSrc = await import("node:fs/promises").then(fs => fs.readFile(axePath, "utf-8"))
  await page.evaluate(axeSrc)
  const v = await page.evaluate(async () => (await window.axe.run({
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"] },
  })).violations)
  expect(v).toEqual([])
})

test("public demo banner and attributed PKLot sample inspection remain accessible", async ({ page }) => {
  await page.route("/api/v1/lots/demo/catalog", async route => {
    const response = await route.fetch()
    const json = await response.json()
    json.mode = "demo"
    json.demoTtlMinutes = 15
    await route.fulfill({ response, json })
  })
  await page.goto("/")
  await expect(page.getByRole("region", { name: "Public demo notice" })).toContainText(
    "Public demo — do not upload private images"
  )
  await page.getByLabel("Source clip").selectOption("pklot-ufpr04-sunny")
  await expect(page.getByText(/PKLot · UFPR04.*CC BY 4\.0/)).toBeVisible()
  await expect(page.locator(".camera img")).toHaveJSProperty("complete", true)
  const axeSrc = await import("node:fs/promises").then(fs => fs.readFile(axePath, "utf-8"))
  await page.evaluate(axeSrc)
  const violations = await page.evaluate(async () => (await window.axe.run({
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"] },
  })).violations)
  expect(violations).toEqual([])
})

async function expectNoAxeViolations(page) {
  const source = await import("node:fs/promises").then(fs => fs.readFile(axePath, "utf-8"))
  await page.evaluate(source)
  const violations = await page.evaluate(async () => (await window.axe.run({
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"] },
  })).violations.map(({ id, nodes }) => ({ id, targets: nodes.flatMap(node => node.target) })))
  expect(violations).toEqual([])
}

const clean = {
  models: ["reference-v1"],
  modelStatus: [
    { modelId: "reference-v1", state: "available", method: null, acquire: [], detail: null },
    { modelId: "cnn-mobilenetv3-v1", state: "missing", method: "train", detail: "missing_artifact:x",
      acquire: ["python -m tools.prepare_pklot", "python -m tools.train_cnn"] },
    { modelId: "detector-yolox-v1", state: "missing", method: "download", detail: "missing_artifact:y",
      acquire: ["python -m tools.download_models"] },
  ],
}

test("uninstalled models list the exact commands and the baseline warns on photos", async ({ page }) => {
  await page.route("/api/v1/lots/demo/catalog", async route => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), ...clean } })
  })
  await page.goto("/")
  await page.getByLabel("Source clip").selectOption("pklot-ufpr04-sunny")
  await expect(page.getByLabel("Model", { exact: true })).toHaveValue("reference-v1")
  await expect(page.getByRole("note")).toContainText("every bay will show as unknown")
  const help = page.getByText("Models you can add (2 not installed)")
  await help.click()
  await expect(page.getByText("python -m tools.train_cnn")).toBeVisible()
  await expect(page.getByText("python -m tools.download_models")).toBeVisible()
  await page.getByLabel("Source clip").selectOption("three-bay")
  await expect(page.getByRole("note")).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    await page.evaluate(() => window.innerWidth))
  await expectNoAxeViolations(page)
})

test("cancelling a half-drawn bay leaves the saved layout untouched and recovers", async ({ page }) => {
  await page.goto("/")
  const pngBuffer = await page.evaluate(async () => {
    const c = document.createElement("canvas")
    c.width = 160; c.height = 120
    c.getContext("2d").fillRect(0, 0, 160, 120)
    const blob = await new Promise(resolve => c.toBlob(resolve, "image/png"))
    return Array.from(new Uint8Array(await blob.arrayBuffer()))
  })
  await page.getByLabel("Choose media files").setInputFiles({
    name: "lot.png", mimeType: "image/png", buffer: Buffer.from(pngBuffer),
  })
  await page.getByRole("button", { name: "Upload & inspect" }).click()
  await expect(page.getByText("Loaded uploaded media (160 × 120, 1 frames)")).toBeVisible()
  await page.getByRole("button", { name: "Draw bay" }).click()
  const canvas = page.locator("canvas.interactive")
  await canvas.scrollIntoViewIfNeeded()
  const box = await canvas.boundingBox()
  await canvas.click({ position: { x: box.width * 0.2, y: box.height * 0.2 } })
  await canvas.click({ position: { x: box.width * 0.5, y: box.height * 0.2 } })
  await page.getByRole("button", { name: "Cancel drawing" }).click()
  await expect(page.getByLabel("Bay ID")).toHaveCount(0)
  await expect(page.getByRole("button", { name: "Save calibration" })).toBeDisabled()
  // Recover: the same gesture now completes a bay.
  await page.getByRole("button", { name: "Draw bay" }).click()
  for (const [x, y] of [[0.1, 0.2], [0.4, 0.2], [0.4, 0.8], [0.1, 0.8]]) {
    await canvas.click({ position: { x: box.width * x, y: box.height * y } })
  }
  await canvas.focus()
  await page.keyboard.press("Enter")
  await expect(page.getByLabel("Bay ID")).toHaveValue("A")
  await page.getByRole("button", { name: "Save calibration" }).click()
  await expect(page.getByText("Calibration saved as revision 1.")).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    await page.evaluate(() => window.innerWidth))
})
