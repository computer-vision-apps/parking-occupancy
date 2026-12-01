import { useEffect, useRef, useState } from "react"
import type { KeyboardEvent, PointerEvent } from "react"
import { frameUrl, type Polygon, type Source, type Space, type State } from "./api"
import { t } from "./content"

const COLORS: Record<State, [string, string]> = {
  OCCUPIED: ["#ffb97c", "#a84f2937"], FREE: ["#81e4d2", "#37ad9633"], UNKNOWN: ["#d9cdfa", "#907eba33"],
}
export const symbols: Record<State, string> = { OCCUPIED: "●", FREE: "◇", UNKNOWN: "△" }

function clamp01(value: number): number {
  return Math.round(Math.max(0, Math.min(1, value)) * 10000) / 10000
}

function pointInPolygon(px: number, py: number, polygon: Polygon): boolean {
  let inside = false
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
    const [xi, yi] = polygon[i]!
    const [xj, yj] = polygon[j]!
    if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) {
      inside = !inside
    }
  }
  return inside
}

function unknownPattern(ctx: CanvasRenderingContext2D): CanvasPattern | null {
  const tile = document.createElement("canvas")
  tile.width = 10
  tile.height = 10
  const tctx = tile.getContext("2d")
  if (!tctx) return null
  tctx.fillStyle = "rgba(144, 126, 186, 0.2)"
  tctx.fillRect(0, 0, 10, 10)
  tctx.strokeStyle = "rgba(217, 205, 250, 0.5)"
  tctx.lineWidth = 1.5
  tctx.beginPath()
  tctx.moveTo(0, 10)
  tctx.lineTo(10, 0)
  tctx.stroke()
  return ctx.createPattern(tile, "repeat")
}

export function Camera({
  source, frame, spaces, readings, selected,
  interactive = false, drawMode = "select", drawingPoints = [],
  onSelectBay, onAddDrawPoint, onFinishDrawing, onCancelDrawing, onUndoDrawPoint,
  onMoveVertex, onNudgeBay,
}: {
  source: Source; frame: number; spaces: Space[]; readings: Record<string, State>; selected?: string
  interactive?: boolean; drawMode?: "select" | "draw"; drawingPoints?: [number, number][]
  onSelectBay?: (spaceId: string) => void
  onAddDrawPoint?: (point: [number, number]) => void
  onFinishDrawing?: () => void
  onCancelDrawing?: () => void
  onUndoDrawPoint?: () => void
  onMoveVertex?: (spaceId: string, vertexIndex: number, point: [number, number]) => void
  onNudgeBay?: (spaceId: string, dx: number, dy: number) => void
}) {
  const overlay = useRef<HTMLCanvasElement>(null)
  const drag = useRef<{ spaceId: string; index: number } | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const path = frameUrl(source, frame)

  useEffect(() => {
    const canvas = overlay.current
    const ctx = canvas?.getContext("2d")
    if (!canvas || !ctx) return
    ctx.clearRect(0, 0, canvas.width, canvas.height)
    const hatch = unknownPattern(ctx)
    const dense = spaces.length > 20
    for (const { spaceId, polygon } of spaces) {
      if (!polygon.every(point => point.every(value => Number.isFinite(value) && value >= 0 && value <= 1))) continue
      const state = readings[spaceId]
      const [stroke, fill] = state ? COLORS[state] : ["#aef2e1", "#45918027"]
      const pts = polygon.map(([x, y]) => [x * canvas.width, y * canvas.height] as const)
      if (!pts.length) continue
      ctx.beginPath()
      pts.forEach(([x, y], i) => i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y))
      ctx.closePath()
      ctx.fillStyle = state === "UNKNOWN" && hatch ? hatch : fill
      ctx.fill()
      ctx.strokeStyle = stroke
      ctx.lineWidth = selected === spaceId ? Math.max(3, canvas.width / 220) : Math.max(1.5, canvas.width / 420)
      ctx.setLineDash(state === "UNKNOWN" ? [7, 5] : [])
      ctx.stroke()
      ctx.setLineDash([])

      if (!dense || selected === spaceId) {
        const point = pts[0]
        if (point) {
          const text = (state ? symbols[state] + " " : "") + spaceId
          const fontPx = Math.max(12, Math.round(canvas.width / 42))
          ctx.font = `600 ${fontPx}px system-ui`
          ctx.fillStyle = "#102028"
          ctx.fillRect(point[0], point[1] + 4, ctx.measureText(text).width + 12, fontPx + 8)
          ctx.fillStyle = stroke
          ctx.fillText(text, point[0] + 6, point[1] + fontPx + 6)
        }
      }

      if (interactive && drawMode === "select" && selected === spaceId) {
        const radius = Math.max(5, canvas.width / 110)
        for (const [vx, vy] of pts) {
          ctx.beginPath()
          ctx.arc(vx, vy, radius, 0, Math.PI * 2)
          ctx.fillStyle = "#ffdc89"
          ctx.fill()
          ctx.strokeStyle = "#10171d"
          ctx.lineWidth = 2
          ctx.stroke()
        }
      }
    }

    if (interactive && drawMode === "draw" && drawingPoints.length > 0) {
      const pts = drawingPoints.map(([x, y]) => [x * canvas.width, y * canvas.height] as const)
      ctx.beginPath()
      pts.forEach(([x, y], i) => i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y))
      ctx.strokeStyle = "#ffdc89"
      ctx.lineWidth = Math.max(2, canvas.width / 260)
      ctx.stroke()
      const radius = Math.max(5, canvas.width / 110)
      pts.forEach(([vx, vy], i) => {
        ctx.beginPath()
        ctx.arc(vx, vy, i === 0 && pts.length >= 3 ? radius * 1.35 : radius, 0, Math.PI * 2)
        ctx.fillStyle = i === 0 && pts.length >= 3 ? "#81e4d2" : "#ffdc89"
        ctx.fill()
      })
    }
  }, [spaces, readings, selected, source.width, source.height, interactive, drawMode, drawingPoints])

  function normalizedPoint(event: PointerEvent<HTMLCanvasElement>): [number, number] {
    const canvas = overlay.current!
    const rect = canvas.getBoundingClientRect()
    return [clamp01((event.clientX - rect.left) / rect.width), clamp01((event.clientY - rect.top) / rect.height)]
  }

  function handlePointerDown(event: PointerEvent<HTMLCanvasElement>) {
    if (!interactive || !overlay.current) return
    const pt = normalizedPoint(event)
    if (drawMode === "draw") {
      if (drawingPoints.length >= 3) {
        const first = drawingPoints[0]!
        const rect = overlay.current.getBoundingClientRect()
        const dx = (pt[0] - first[0]) * rect.width
        const dy = (pt[1] - first[1]) * rect.height
        if (Math.hypot(dx, dy) <= 14) {
          onFinishDrawing?.()
          return
        }
      }
      onAddDrawPoint?.(pt)
      return
    }
    const sel = spaces.find(s => s.spaceId === selected)
    if (sel) {
      const rect = overlay.current.getBoundingClientRect()
      const hitIndex = sel.polygon.findIndex(([vx, vy]) =>
        Math.hypot((pt[0] - vx) * rect.width, (pt[1] - vy) * rect.height) <= 14
      )
      if (hitIndex !== -1) {
        drag.current = { spaceId: sel.spaceId, index: hitIndex }
        event.currentTarget.setPointerCapture(event.pointerId)
        return
      }
    }
    const hit = spaces.find(s => pointInPolygon(pt[0], pt[1], s.polygon))
    if (hit) onSelectBay?.(hit.spaceId)
  }

  function handlePointerMove(event: PointerEvent<HTMLCanvasElement>) {
    if (!interactive || !drag.current) return
    onMoveVertex?.(drag.current.spaceId, drag.current.index, normalizedPoint(event))
  }

  function handlePointerUp(event: PointerEvent<HTMLCanvasElement>) {
    if (drag.current) {
      drag.current = null
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId)
      }
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLCanvasElement>) {
    if (!interactive) return
    if (drawMode === "draw") {
      if (event.key === "Enter" && drawingPoints.length >= 3) {
        event.preventDefault(); onFinishDrawing?.()
      } else if (event.key === "Backspace") {
        event.preventDefault(); onUndoDrawPoint?.()
      } else if (event.key === "Escape") {
        event.preventDefault(); onCancelDrawing?.()
      }
      return
    }
    if (!selected) return
    const step = event.shiftKey ? 0.02 : 0.005
    const deltas: Record<string, [number, number]> = {
      ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step],
    }
    const delta = deltas[event.key]
    if (delta) {
      event.preventDefault()
      onNudgeBay?.(selected, delta[0], delta[1])
    }
  }

  return <>
    <div className="camera" style={{ aspectRatio: `${source.width} / ${source.height}` }}>
      <img key={path + attempt} src={path + "&previewRetry=" + attempt} alt={t("cameraAlt")}
        width={source.width} height={source.height} onLoad={() => setFailed(false)} onError={() => setFailed(true)} />
      <canvas ref={overlay} width={source.width} height={source.height}
        className={interactive ? "interactive" : undefined}
        tabIndex={interactive ? 0 : undefined}
        role={interactive ? "application" : undefined}
        aria-label={interactive ? t("canvasLabel") : undefined}
        aria-hidden={interactive ? undefined : true}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onDoubleClick={() => { if (interactive && drawMode === "draw" && drawingPoints.length >= 3) onFinishDrawing?.() }}
        onKeyDown={handleKeyDown} />
    </div>
    {failed && <div className="notice" role="alert">{t("imageError")}{" "}
      <button type="button" className="quiet" onClick={() => setAttempt(attempt + 1)}>{t("retry")}</button>
    </div>}
  </>
}
