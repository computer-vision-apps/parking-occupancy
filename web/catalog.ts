import { useCallback, useEffect, useRef, useState } from "react"
import { request, type Catalog } from "./api"
import { compatibleModels } from "./ModelHelp"

/** "verified" is the only state in which media may leave the page. */
export type Verification = "checking" | "verified" | "unverified"

type Fields = Record<string, unknown>
const isRecord = (value: unknown): value is Fields => !!value && typeof value === "object" && !Array.isArray(value)
const isText = (value: unknown): value is string => typeof value === "string" && value.length > 0
const isPositive = (value: unknown) => typeof value === "number" && Number.isFinite(value) && value > 0
const listOf = (value: unknown, check: (item: unknown) => boolean) => Array.isArray(value) && value.every(check)

function isSource(value: unknown) {
  return isRecord(value) && isText(value.id) && ["image", "video", "timelapse"].includes(value.kind as string)
    && [value.width, value.height, value.frames, value.fps].every(isPositive)
    && isText(value.condition) && Array.isArray(value.suggestedSpaces)
}

function isStatus(value: unknown) {
  return isRecord(value) && isText(value.modelId) && listOf(value.acquire, isText)
    && ["available", "missing", "refused"].includes(value.state as string)
}

/** The mode decides what the user is told about their media, so an unclear answer is refused. */
export function isCatalog(value: unknown): value is Catalog {
  if (!isRecord(value)) return false
  const { mode, demoTtlMinutes } = value
  const known = mode === "local" || (mode === "demo" && Number.isInteger(demoTtlMinutes) && isPositive(demoTtlMinutes))
  return known && listOf(value.models, isText) && listOf(value.modelStatus, isStatus) && listOf(value.sources, isSource)
}

/** Uploads have no empty-lot reference, so only trained models can estimate them. */
export function canEstimateUploads(catalog: Catalog) {
  return compatibleModels(catalog.models, { hasReference: false }).length > 0
}

/** True when what the user was told before choosing to upload is no longer accurate. */
export function uploadHandlingChanged(shown: Catalog, current: Catalog) {
  return shown.mode !== current.mode
    || (current.mode === "demo" && shown.demoTtlMinutes !== current.demoTtlMinutes)
    || (canEstimateUploads(shown) && !canEstimateUploads(current))
}

export function useCatalog() {
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [status, setStatus] = useState<Verification>("checking")
  const latest = useRef(0)

  // Only the current request can update the notice or authorize a caller to submit media.
  const load = useCallback((signal?: AbortSignal): Promise<Catalog | null> => {
    const ticket = ++latest.current
    const limit = AbortSignal.timeout(5000)
    return request<unknown>("/catalog", { signal: signal ? AbortSignal.any([signal, limit]) : limit }).then(data => {
      if (ticket !== latest.current || signal?.aborted) return null
      if (!isCatalog(data)) throw new Error("invalid_catalog")
      setCatalog(data)
      setStatus("verified")
      return data
    }).catch((error: unknown) => {
      if (ticket !== latest.current || signal?.aborted) return null
      setStatus("unverified")
      throw error
    })
  }, [])

  const verify = useCallback(() => {
    setStatus("checking")
    return load()
  }, [load])

  useEffect(() => {
    const abort = new AbortController()
    // The rejection is already recorded as "unverified" above.
    load(abort.signal).catch(() => undefined)
    return () => abort.abort()
  }, [load])

  return { catalog, status, verify, setCatalog }
}
