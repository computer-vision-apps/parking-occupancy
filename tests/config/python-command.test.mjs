import assert from "node:assert/strict"
import { test } from "node:test"
import { pythonCommand } from "../browser/python-command.mjs"

const none = () => false

test("an explicit CV04_PYTHON wins on every platform", () => {
  const env = { CV04_PYTHON: "/opt/py/bin/python" }
  assert.equal(pythonCommand({ platform: "linux", env, exists: () => true }), "/opt/py/bin/python")
  assert.equal(pythonCommand({ platform: "win32", env, exists: () => true }), "/opt/py/bin/python")
})

test("uses the repository virtual environment when it exists", () => {
  const seen = []
  const exists = path => { seen.push(path); return true }
  assert.equal(pythonCommand({ platform: "linux", env: {}, exists }), ".venv/bin/python")
  assert.equal(pythonCommand({ platform: "win32", env: {}, exists }), ".venv\\Scripts\\python.exe")
  assert.deepEqual(seen, [".venv/bin/python", ".venv\\Scripts\\python.exe"])
})

test("falls back to the interpreter on PATH when there is no virtual environment (hosted CI)", () => {
  assert.equal(pythonCommand({ platform: "linux", env: {}, exists: none }), "python")
  assert.equal(pythonCommand({ platform: "win32", env: {}, exists: none }), "python")
})

test("rejects an interpreter value that could inject shell syntax", () => {
  assert.throws(() => pythonCommand({ platform: "linux", env: { CV04_PYTHON: "python; rm -rf ." }, exists: none }))
})
