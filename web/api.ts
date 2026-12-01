import type { Key } from "./content"

export const states = ["OCCUPIED", "FREE", "UNKNOWN"] as const
export type State = typeof states[number]
export type Model = string
export type Polygon = [number, number][]
export type Space = { spaceId: string; polygon: Polygon }
export type Source = {
  id: string; kind: "image" | "video" | "timelapse"; width: number; height: number; frames: number; fps: number
  condition: string; split: string; attribution?: string | null; suggestedSpaces: Space[]
}
export type Catalog = { width: number; height: number; fps: number; frames: number; models: Model[]; sources: Source[] }
export type Calibration = { sourceId: string; configVersion: number; spaces: Space[] }
export type BayReading = { spaceId: string; state: State; confidence: number | null; reason: Key }
export type Counts = { occupied: number; free: number; unknown: number; total: number }
export type Occupancy = Counts & {
  asOf: string | null; stale: boolean; reason: Key; runId: string | null; spaces: BayReading[]
}
export type Run = Counts & {
  runId: string; sourceId: string; sourceHash: string; modelVersion: Model; configVersion: number; completedAtUtc: string
  asOf: string | null; spaces: BayReading[]; performance: { p50Ms: number; p95Ms: number }
  frameCount?: number; fps?: number; width?: number; height?: number
}
export type SpaceEvent = BayReading & { eventId: string; frame: number; seconds: number }
export type Correction = { frame: number; spaceId: string; label: State; atUtc: string }
export type RunDetail = Run & { calibration: Space[]; events: SpaceEvent[]; corrections: Correction[] }
export type Fraction = { count: number; denominator: number }
type Trial = { frame: number; spaceId: string; seconds: number | null }
type Delay = { arrival: Trial[]; departure: Trial[] }
export type Failure = BayReading & { frame: number; expected: State }
export type Evaluation = { available: false; reason: string } | {
  available: true; condition: string; samples: number; confusion: Record<State, Record<State, number>>
  falseVacancy: Fraction; unknownCoverage: Fraction; occupiedPrecision: Fraction; occupiedRecall: Fraction
  rawDelay: Delay; smoothedDelay: Delay; failures: Failure[]
}

const root = "/api/v1/lots/demo"

export class RequestError extends Error {
  constructor(readonly code: string, readonly status: number) {
    super(code)
  }
}

export function errorKey(error: unknown): Key {
  if (!(error instanceof RequestError)) return "offline"
  const messages: Record<string, Key> = {
    calibration_conflict: "conflict", invalid_request: "invalidRequest", invalid_polygon: "invalidPolygon",
    overlapping_spaces: "invalidPolygon", duplicate_space: "invalidPolygon", invalid_clip: "invalidClip",
    clip_unavailable: "clipUnavailable", processing_busy: "processingBusy", calibration_required: "saveFirst",
  }
  return messages[error.code] ?? "genericError"
}

export async function request<T>(path: string, options?: { body?: unknown; signal?: AbortSignal }): Promise<T> {
  const signal = options?.signal ?? AbortSignal.timeout(5000)
  const response = await fetch(root + path, options?.body === undefined ? { signal } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(options.body), signal,
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new RequestError(typeof payload?.code === "string" ? payload.code : "request_failed", response.status)
  }
  return response.json() as Promise<T>
}

export function sourceQuery(source: Source) {
  return "?sourceId=" + encodeURIComponent(source.id)
}

export function frameUrl(source: Source, frame: number) {
  return root + "/frame" + sourceQuery(source) + "&frame=" + frame
}
