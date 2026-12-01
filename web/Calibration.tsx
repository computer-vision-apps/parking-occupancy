import { useId } from "react"
import type { Space } from "./api"
import { t } from "./content"

export type DraftBay = { spaceId: string; polygon: [string, string][] }

export function draftFrom(spaces: Space[]): DraftBay[] {
  return spaces.map(({ spaceId, polygon }) => ({ spaceId, polygon: polygon.map(([x, y]) => [String(x), String(y)]) }))
}

export function parseDraft(spaces: DraftBay[]): Space[] {
  return spaces.map(({ spaceId, polygon }) => ({
    spaceId, polygon: polygon.map(([x, y]) => [x.trim() ? Number(x) : NaN, y.trim() ? Number(y) : NaN]),
  }))
}

export function CalibrationEditor({ draft, selected, select, update, disabled }: {
  draft: DraftBay[]; selected: number; select: (index: number) => void; update: (value: DraftBay[]) => void
  disabled: boolean
}) {
  const prefix = useId()
  const bay = draft[selected]
  function edit(next: DraftBay) {
    update(draft.map((item, i) => i === selected ? next : item))
  }

  function addBay() {
    const letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("")
    let nextId = letters.find(letter => !draft.some(item => item.spaceId === letter))
    if (!nextId) {
      let n = 1
      while (draft.some(item => item.spaceId === `B${n}`)) n += 1
      nextId = `B${n}`
    }
    update([...draft, { spaceId: nextId, polygon: [["0.12", "0.25"], ["0.3", "0.25"],
      ["0.3", "0.72"], ["0.12", "0.72"]] }])
    select(draft.length)
  }

  function removeBay() {
    select(Math.max(0, selected - 1))
    update(draft.filter((_, i) => i !== selected))
  }

  return <fieldset disabled={disabled} className="editor-fields">
    <legend className="sr-only">{t("calibration")}</legend>
    {bay ? <>
      <div className="form-pair">
        <label>{t("selectBay")}
          <select value={selected} onChange={event => select(Number(event.target.value))}>
            {draft.map((item, i) => <option key={i} value={i}>{t("bay", { space: item.spaceId || i + 1 })}</option>)}
          </select>
        </label>
        <label>{t("bayId")}
          <input value={bay.spaceId} required pattern="[A-Z][A-Z0-9\-]{0,15}" maxLength={16}
            onChange={e => edit({ ...bay, spaceId: e.target.value.toUpperCase() })} />
        </label>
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
    </div>
  </fieldset>
}
