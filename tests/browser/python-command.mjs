import { existsSync } from "node:fs"

const SAFE_INTERPRETER = /^[A-Za-z0-9_.:\\/ -]+$/

/**
 * Pick the Python interpreter that starts the API for browser tests.
 * CV04_PYTHON wins, then the repository virtual environment, then `python` on PATH
 * (the interpreter that actions/setup-python installs in CI).
 */
export function pythonCommand({ platform = process.platform, env = process.env, exists = existsSync } = {}) {
  const configured = env.CV04_PYTHON
  if (configured) {
    if (!SAFE_INTERPRETER.test(configured)) throw new Error("CV04_PYTHON contains unsupported characters")
    return configured
  }
  const venv = platform === "win32" ? ".venv\\Scripts\\python.exe" : ".venv/bin/python"
  return exists(venv) ? venv : "python"
}
