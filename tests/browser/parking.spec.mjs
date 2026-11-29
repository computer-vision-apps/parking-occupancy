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

test("keyboard calibration, both models, review, compare, and covered feed", async ({ page, request, baseURL }) => {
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
  const run = page.getByRole("button", { name: "Run replay" })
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
  await page.getByLabel("Model", { exact: true }).selectOption("crop-exemplars-v1")
  await run.click()
  await expect(page.getByRole("region", { name: "Model comparison for this revision" })).toBeVisible()
  await expect(page.getByRole("region", { name: "Ground truth × estimated state" })).toBeVisible()
  await expect(page.locator(".camera img")).toHaveJSProperty("complete", true)
  await expect.poll(() => page.locator(".camera img").evaluate(img => img.naturalWidth)).toBe(480)
  if (process.env.CV04_SCREENSHOT) {
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: "docs/dashboard.png" })
  }
  // Playwright injects the accessibility probe into the execution context.
  const source = await import("node:fs/promises").then(fs => fs.readFile(axePath, "utf-8"))
  await page.evaluate(source)
  const violations = await page.evaluate(async () => (await window.axe.run({
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"] },
  })).violations.map(({ id, nodes }) => ({ id, targets: nodes.flatMap(node => node.target) })))
  expect(violations).toEqual([])
  const [hash, current] = await Promise.all([
    request.get(api + "/runs").then(response => response.json()),
    request.get(api + "/occupancy").then(response => response.json()),
  ])
  expect(hash).toHaveLength(2)
  expect(current.free).toBe(1)

  await page.getByLabel("Source clip").selectOption("covered-feed")
  await run.click()
  await expect(page.getByText("0 occupied · 0 free · 3 unknown")).toBeVisible()
  await expect(page.getByText("Observation lost", { exact: true })).toBeVisible()
  expect(errors).toEqual([])
  expect(foreign).toEqual([])
})

test.describe("narrow touch viewport", () => {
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
  await page.getByRole("button", { name: "Run replay" }).click()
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
