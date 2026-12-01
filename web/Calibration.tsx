import { useId, useRef, useState } from "react"
import type { ChangeEvent } from "react"
import { errorKey, exportLayoutUrl, importLayout, type Source, type Space } from "./api"
import { t, type Key } from "./content"

export type DraftBay = { spaceId: string; polygon: [string, string][] }

export function draftFrom(spaces: Space[]): DraftBay[] {
  return spaces.map(({ spaceId, polygon }) => ({ spaceId, polygon: polygon.map(([x, y]) => [String(x), String(y)]) }))
}

export function parseDraft(spaces: DraftBay[]): Space[] {
  return spaces.map(({ spaceId, polygon }) => ({
    spaceId, polygon: polygon.map(([x, y]) => [x.trim() ? Number(x) : NaN, y.trim() ? Number(y) : NaN]),
  }))
}

export function nextBayId(draft: DraftBay[]): string {
  const letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("")
  const freeLetter = letters.find(letter => !draft.some(item => item.spaceId === letter))
  if (freeLetter) return freeLetter
  let n = 1
  while (draft.some(item => item.spaceId === `S${n}`)) n += 1
  return `S${n}`
}

export function clampCoord(value: number): string {
  return String(Math.round(Math.max(0, Math.min(1, value)) * 10000) / 10000)
}

export function nudgePolygon(polygon: [string, string][], dx: number, dy: number): [string, string][] {
  return polygon.map(([x, y]) => [clampCoord((Number(x) || 0) + dx), clampCoord((Number(y) || 0) + dy)])
}

export function CalibrationEditor({
  source, draft, selected, select, update, disabled,
  drawMode, onStartDraw, onFinishDraw, onCancelDraw, onUndoDraw, canFinishDraw,
}: {
  source: Source; draft: DraftBay[]; selected: number; select: (index: number) => void
  update: (value: DraftBay[]) => void; disabled: boolean
  drawMode: "select" | "draw"; onStartDraw: () => void; onFinishDraw: () => void
  onCancelDraw: () => void; onUndoDraw: () => void; canFinishDraw: boolean
}) {
  const prefix = useId()
  const importRef = useRef<HTMLInputElement>(null)
  const [importNotice, setImportNotice] = useState<{ text: string; alert: boolean } | null>(null)
  const bay = draft[selected]

  function edit(next: DraftBay) {
    update(draft.map((item, i) => i === selected ? next : item))
  }

  function addBay() {
    if (draft.length >= 256) return
    const nextId = nextBayId(draft)
    update([...draft, { spaceId: nextId, polygon: [["0.12", "0.25"], ["0.3", "0.25"], ["0.3", "0.72"], ["0.12", "0.72"]] }])
    select(draft.length)
  }

  function duplicateBay() {
    if (!bay || draft.length >= 256) return
    const xs = bay.polygon.map(([x]) => Number(x) || 0)
    const ys = bay.polygon.map(([, y]) => Number(y) || 0)
    const minX = Math.min(...xs), maxX = Math.max(...xs), width = maxX - minX
    const minY = Math.min(...ys), maxY = Math.max(...ys), height = maxY - minY
    const pad = 0.02
    let dx = 0, dy = 0
    if (maxX + width + pad <= 0.99) dx = width + pad
    else if (minX - width - pad >= 0.01) dx = -(width + pad)
    else if (maxY + height + pad <= 0.99) dy = height + pad
    else if (minY - height - pad >= 0.01) dy = -(height + pad)
    else dx = maxX <= 0.94 ? 0.04 : -0.04
    const nextId = nextBayId(draft)
    update([...draft, { spaceId: nextId, polygon: nudgePolygon(bay.polygon, dx, dy) }])
    select(draft.length)
  }

  function removeBay() {
    select(Math.max(0, selected - 1))
    update(draft.filter((_, i) => i !== selected))
  }

  async function handleImport(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    if (!file) return
    setImportNotice(null)
    try {
      if (file.size > 950_000) throw new Error("layout_too_large")
      const content = await file.text()
      const fmt: "pklot_xml" | "json" = file.name.toLowerCase().endsWith(".xml") || content.trimStart().startsWith("<")
        ? "pklot_xml" : "json"
      const result = await importLayout(source.id, fmt, content)
      update(draftFrom(result.spaces))
      select(0)
      setImportNotice({ text: t("importedLayout", { count: result.spaces.length }), alert: false })
    } catch (err) {
      const key: Key = err instanceof Error && err.message === "layout_too_large" ? "invalidLayoutFile" : errorKey(err)
      setImportNotice({ text: t(key), alert: true })
    } finally {
      if (importRef.current) importRef.current.value = ""
    }
  }

  return <fieldset disabled={disabled} className="editor-fields">
    <legend className="sr-only">{t("calibration")}</legend>
    <div className="actions">
      {drawMode === "select" ? (
        <button type="button" onClick={onStartDraw} disabled={draft.length >= 256}>{t("drawBay")}</button>
      ) : <>
        <button type="button" onClick={onFinishDraw} disabled={!canFinishDraw}>{t("finishBay")}</button>
        <button type="button" className="quiet" onClick={onUndoDraw}>{t("undoVertex")}</button>
        <button type="button" className="quiet" onClick={onCancelDraw}>{t("cancelDraw")}</button>
      </>}
      <button type="button" className="quiet" onClick={duplicateBay} disabled={!bay || draft.length >= 256}>
        {t("duplicateBay")}</button>
    </div>
    {bay ? <>
      <div className="form-pair">
        <label>{t("selectBay")}
          <select value={selected} onChange={event => select(Number(event.target.value))}>
            {draft.map((item, i) => <option key={i} value={i}>{t("bay", { space: item.spaceId || i + 1 })}</option>)}
          </select>
        </label>
        <label>{t("bayId")}
          <input value={bay.spaceId} required pattern="[A-Z0-9][A-Z0-9_\-]{0,15}" maxLength={16}
            onChange={e => edit({ ...bay, spaceId: e.target.value.toUpperCase() })} />
        </label>
      </div>
      <div className="nudge-bar">
        <button type="button" className="quiet" onClick={() => edit({ ...bay, polygon: nudgePolygon(bay.polygon, -0.005, 0) })}>
          {t("nudgeLeft")}</button>
        <button type="button" className="quiet" onClick={() => edit({ ...bay, polygon: nudgePolygon(bay.polygon, 0, -0.005) })}>
          {t("nudgeUp")}</button>
        <button type="button" className="quiet" onClick={() => edit({ ...bay, polygon: nudgePolygon(bay.polygon, 0, 0.005) })}>
          {t("nudgeDown")}</button>
        <button type="button" className="quiet" onClick={() => edit({ ...bay, polygon: nudgePolygon(bay.polygon, 0.005, 0) })}>
          {t("nudgeRight")}</button>
      </div>
      <div className="coordinates">
        {bay.polygon.map((point, i) => <div className="form-pair" key={i}>
          {(["x", "y"] as const).map((axis, n) => <label key={axis} htmlFor={prefix + i + axis}>
            {t(axis, { index: i + 1 })}
            <input id={prefix + i + axis} type="number" required min="0" max="1" step="any" value={point[n]}
              onChange={e => edit({ ...bay, polygon: bay.polygon.map((value, index) =>
                index === i ? (n === 0 ? [e.target.value, value[1]] : [value[0], e.target.value]) : value) })} />
          </label>)}
        </div>)}
      </div>
      <div className="actions">
        <button type="button" className="quiet" disabled={bay.polygon.length >= 8}
          onClick={() => edit({ ...bay, polygon: [...bay.polygon, ["0.1", "0.1"]] })}>{t("addVertex")}</button>
        <button type="button" className="quiet" disabled={bay.polygon.length <= 3}
          onClick={() => edit({ ...bay, polygon: bay.polygon.slice(0, -1) })}>{t("removeVertex")}</button>
      </div>
    </> : <p className="muted">{t("emptyDraft")}</p>}
    <div className="actions">
      <button type="button" className="quiet" onClick={addBay} disabled={draft.length >= 256}>{t("addBay")}</button>
      <button type="button" className="quiet" onClick={removeBay} disabled={!bay}>{t("removeBay")}</button>
      <label className="file-button quiet">{t("importLayout")}
        <input ref={importRef} type="file" accept=".xml,.json,text/xml,application/json"
          onChange={e => void handleImport(e)} />
      </label>
      <a className="button-link quiet" href={exportLayoutUrl(source)} download>{t("exportLayout")}</a>
    </div>
    {importNotice && <p className={importNotice.alert ? "notice" : "muted"}
      role={importNotice.alert ? "alert" : "status"}>{importNotice.text}</p>}
  </fieldset>
}
