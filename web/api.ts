import type { Key } from "./content"

export const states = ["OCCUPIED", "FREE", "UNKNOWN"] as const
export type State = typeof states[number]
export type Model = string
export type Polygon = [number, number][]
export type Space = { spaceId: string; polygon: Polygon }
export type Source = {
  id: string; kind: "image" | "video" | "timelapse"; width: number; height: number; frames: number; fps: number
  condition: string; split: string; attribution?: string | null; isUpload?: boolean; suggestedSpaces: Space[]
  hasReference?: boolean
}
export type ModelStatus = {
  modelId: string; state: "available" | "missing" | "refused"; method: "download" | "train" | null
  acquire: string[]; detail: string | null
}
export type Catalog = {
  width: number; height: number; fps: number; frames: number
  mode?: "local" | "demo"; demoTtlMinutes?: number
  models: Model[]; modelStatus?: ModelStatus[]; sources: Source[]
}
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
export type SplitSummary = {
  images: number; baysTotal: number; medianBaysPerImage: number
  precision: number; recall: number; f1: number
  falseVacancyRate: number; falseVacancyCount: number; trueOccupiedCount: number
  unknownRate: number; unknownCount: number
  confusion: Record<State, Record<State, number>>
  p50Ms: number; p95Ms: number
  days: number
  intervals: Record<"precision" | "recall" | "f1" | "falseVacancyRate" | "unknownRate", [number, number]>
}
export type RealModelReport = {
  sha256: string
  overall: SplitSummary
  inDomain: SplitSummary
  crossLot: SplitSummary
  byWeather: Record<string, SplitSummary>
  heldOutByWeather: Record<string, SplitSummary>
  byLot: Record<string, SplitSummary>
}
export type LatencySummary = { images: number; p50Ms: number; p95Ms: number; medianBays: number; msPerBay: number }
export type LatencyReport = {
  workload: string; hardware: string
  models: Record<string, { all: LatencySummary; byLot: Record<string, LatencySummary> }>
}
export type FailureGalleryItem = {
  id: string; filename: string; modelId: string; lot: string; weather: string
  spaceId: string; expected: State; predicted: State; confidence: number | null
  reason: string; category: string; summary: string; attribution: string
}
export type SyntheticConditionSummary = {
  samples: number
  falseVacancy: Fraction
  unknownCoverage: Fraction
  smoothedDelay: {
    arrival: { delaysSeconds: number[]; missed: number; denominator: number }
    departure: { delaysSeconds: number[]; missed: number; denominator: number }
  }
}
export type RealEvaluationBundle = {
  lotId: string
  real: {
    schemaVersion: number; generatedAtUtc: string; dataset: string; hardware: string; python: string
    splits: {
      trainLots: string[]; crossLotHoldout: string; inDomainImagesEvaluated: number; crossLotImagesEvaluated: number
      lots: Record<string, { images: number; bays: number; days: number }>
    }
    models: Record<string, RealModelReport>
    failureGallery?: FailureGalleryItem[]
  }
  latency: LatencyReport | null
  synthetic: {
    schemaVersion: number; dataset: string; python: string
    models: Record<string, {
      clips: number; p50Ms: number; p95Ms: number; computeFps: number
      conditions: Record<string, SyntheticConditionSummary>
    }>
  } | null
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
    clip_unavailable: "clipUnavailable", processing_busy: "processingBusy", rate_limited: "rateLimited",
    demo_capacity: "demoFull", model_unavailable: "modelUnavailable", invalid_visitor: "invalidVisitor",
    job_cpu_limit: "jobCpuLimit", calibration_required: "saveFirst",
    media_too_large: "mediaTooLarge", unsupported_media_type: "unsupportedMedia", unsupported_codec: "unsupportedMedia",
    invalid_image: "unsupportedMedia", invalid_video: "unsupportedMedia", video_too_long: "videoTooLong",
    too_many_frames: "videoTooLong", video_memory_limit: "videoTooLong", invalid_dimensions: "invalidDimensions",
    dimensions_too_large: "invalidDimensions", invalid_aspect_ratio: "invalidDimensions",
    mismatched_dimensions: "mismatchedDimensions", invalid_xml: "invalidLayoutFile",
    invalid_json: "invalidLayoutFile", invalid_layout: "invalidLayoutFile", empty_layout: "invalidLayoutFile",
    layout_too_large: "invalidLayoutFile",
  }
  return messages[error.code] ?? "genericError"
}

export async function request<T>(path: string, options?: { body?: unknown; signal?: AbortSignal }): Promise<T> {
  const signal = options?.signal ?? AbortSignal.timeout(15000)
  const response = await fetch(root + path, options?.body === undefined ? { signal } : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(options.body), signal,
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new RequestError(typeof payload?.code === "string" ? payload.code : "request_failed", response.status)
  }
  return response.json() as Promise<T>
}

export async function uploadMedia(files: File[]): Promise<Source> {
  const form = new FormData()
  for (const file of files) form.append("files", file, file.name)
  const response = await fetch(root + "/uploads", {
    method: "POST", body: form, signal: AbortSignal.timeout(30000),
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new RequestError(typeof payload?.code === "string" ? payload.code : "request_failed", response.status)
  }
  const data = await response.json() as { source: Source }
  return data.source
}

export async function importLayout(
  sourceId: string, format: "pklot_xml" | "json", content: string,
): Promise<{ sourceId: string; spaces: Space[] }> {
  return request<{ sourceId: string; spaces: Space[] }>("/layouts/import", {
    body: { sourceId, format, content },
  })
}

export function exportLayoutUrl(source: Source) {
  return root + "/layouts/export" + sourceQuery(source)
}

export function sourceQuery(source: Source) {
  return "?sourceId=" + encodeURIComponent(source.id)
}

export function frameUrl(source: Source, frame: number) {
  return root + "/frame" + sourceQuery(source) + "&frame=" + frame
}
