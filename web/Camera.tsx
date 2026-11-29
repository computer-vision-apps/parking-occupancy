import { useEffect, useRef, useState } from "react"
import { frameUrl, type Source, type Space, type State } from "./api"
import { t } from "./content"

const COLORS: Record<State, [string, string]> = {
  OCCUPIED: ["#ffb97c", "#a84f2937"], FREE: ["#81e4d2", "#37ad9633"], UNKNOWN: ["#d9cdfa", "#907eba33"],
}
export const symbols: Record<State, string> = { OCCUPIED: "●", FREE: "◇", UNKNOWN: "△" }

export function Camera({ source, frame, spaces, readings, selected }: {
  source: Source; frame: number; spaces: Space[]; readings: Record<string, State>; selected?: string
}) {
  const overlay = useRef<HTMLCanvasElement>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const path = frameUrl(source, frame)
  useEffect(() => {
    const canvas = overlay.current
    const ctx = canvas?.getContext("2d")
    if (!canvas || !ctx) return
    ctx.clearRect(0, 0, canvas.width, canvas.height)
    for (const { spaceId, polygon } of spaces) {
      if (!polygon.every(point => point.every(value => Number.isFinite(value) && value >= 0 && value <= 1))) continue
      const state = readings[spaceId]
      const [stroke, fill] = state ? COLORS[state] : ["#aef2e1", "#45918027"]
      const pts = polygon.map(([x, y]) => [x * canvas.width, y * canvas.height] as const)
      if (!pts.length) continue
      ctx.beginPath()
      pts.forEach(([x, y], i) => i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y))
      ctx.closePath()
      ctx.fillStyle = fill
      ctx.fill()
      ctx.strokeStyle = stroke
      ctx.lineWidth = selected === spaceId ? 4 : 2
      ctx.setLineDash(state === "UNKNOWN" ? [7, 5] : [])
      ctx.stroke()
      const point = pts[0]
      if (!point) continue
      const text = (state ? symbols[state] + " " : "") + spaceId
      ctx.font = "600 13px system-ui"
      ctx.fillStyle = "#102028"
      ctx.fillRect(point[0], point[1] + 4, ctx.measureText(text).width + 14, 22)
      ctx.fillStyle = stroke
      ctx.fillText(text, point[0] + 7, point[1] + 20)
    }
  }, [spaces, readings, selected])

  return <>
    <div className="camera">
      <img key={path + attempt} src={path + "&previewRetry=" + attempt} alt={t("cameraAlt")}
        width="480" height="280" onLoad={() => setFailed(false)} onError={() => setFailed(true)} />
      <canvas ref={overlay} width={480} height={280} aria-hidden="true" />
    </div>
    {failed && <div className="notice" role="alert">{t("imageError")}{" "}
      <button type="button" className="quiet" onClick={() => setAttempt(attempt + 1)}>{t("retry")}</button>
    </div>}
  </>
}
