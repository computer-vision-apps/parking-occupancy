import { useCallback, useEffect, useRef, useState } from "react"
import type { FormEvent } from "react"
import { Camera, symbols } from "./Camera"
import { CalibrationEditor, clampCoord, draftFrom, nextBayId, nudgePolygon, parseDraft, type DraftBay } from "./Calibration"
import { Comparison, Review, StateMark } from "./Review"
import { ModelHelp, compatibleModels } from "./ModelHelp"
import { errorKey, request, RequestError, sourceQuery, states, type Calibration, type Catalog, type Evaluation,
  type Model, type Occupancy, type Run, type RunDetail, type Source, type State } from "./api"
import { formattedTime, percent, t, type Key } from "./content"

export type DraftSession = { base: Calibration; draft: DraftBay[] }
type LoadedRun = { detail: RunDetail; evaluation: Evaluation }
type Notice = { key: Key; alert: boolean; version?: number }

/** The server no longer has this source: an expired or removed upload, not an outage. */
const isGone = (error: unknown) => error instanceof RequestError && error.code === "source_not_found"

function Summary({ occupancy, offline }: { occupancy: Occupancy; offline: boolean }) {
  const counts = offline ? { occupied: 0, free: 0, unknown: occupancy.total } : occupancy
  return <section className="summary" aria-label={t("overview")} id="overview">
    <div className="summary-meta">
      <div><span className={offline || occupancy.stale ? "status stale" : "status"}>
        {offline ? t("offline") : t(occupancy.reason)}</span>
        <span className="total">{t("total", { count: occupancy.total })}</span></div>
      <span className="muted">{occupancy.asOf
        ? t("lastObservation", { time: formattedTime(occupancy.asOf) }) : t("noObservation")}</span>
    </div>
    <dl className="summary-grid">
      {states.map((state, i) => <div className={"summary-card " + state.toLowerCase()} key={state}>
        <dt><span aria-hidden="true">{symbols[state]}</span> {t(state)}</dt>
        <dd>{[counts.occupied, counts.free, counts.unknown][i]}</dd>
      </div>)}
    </dl>
  </section>
}

export function Workspace({ source, catalog, drafts, refreshCatalog, showSample, onGone }: {
  source: Source; catalog: Catalog; drafts: Map<string, DraftSession>
  refreshCatalog: () => Promise<void>; showSample?: () => void; onGone: (sourceId: string) => void
}) {
  const query = sourceQuery(source)
  const [config, setConfig] = useState<Calibration | null>(null)
  const [occupancy, setOccupancy] = useState<Occupancy | null>(null)
  const [history, setHistory] = useState<Run[]>([])
  const [active, setActive] = useState<LoadedRun | null>(null)
  const [draft, setDraft] = useState<DraftBay[]>([])
  const [selected, setSelected] = useState(0)
  const [drawMode, setDrawMode] = useState<"select" | "draw">("select")
  const [drawingPoints, setDrawingPoints] = useState<[number, number][]>([])
  const [reviewBay, setReviewBay] = useState("")
  const [view, setView] = useState<"calibration" | "replay">("calibration")
  const [frame, setFrame] = useState(Math.max(0, source.frames - 1))
  const [selectedModel, setModel] = useState<Model>("")
  const models = compatibleModels(catalog.models, source)
  const model = models.includes(selectedModel) ? selectedModel : models[0]
  const [checkingModels, setCheckingModels] = useState(false)
  const [busy, setBusy] = useState<"save" | "run" | "review" | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [latest, setLatest] = useState<Calibration | null>(null)
  const [networkError, setNetworkError] = useState<Key | null>(null)
  const [attempt, setAttempt] = useState(0)
  const cameraHeading = useRef<HTMLHeadingElement>(null)

  const loadRun = useCallback(async (id: string, signal?: AbortSignal) => {
    const path = "/runs/" + id
    const [detail, evaluation] = await Promise.all([
      request<RunDetail>(path, { signal }), request<Evaluation>(path + "/evaluation", { signal }),
    ])
    setActive({ detail, evaluation })
    setReviewBay(current => detail.calibration.some(space => space.spaceId === current)
      ? current : detail.calibration[0]?.spaceId ?? "")
  }, [])

  useEffect(() => {
    const abort = new AbortController()
    const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(5000)])
    const load = async () => {
      const [saved, current, runs] = await Promise.all([
        request<Calibration>("/spaces" + query, { signal }), request<Occupancy>("/occupancy" + query, { signal }),
        request<Run[]>("/runs" + query, { signal }),
      ])
      if (abort.signal.aborted) return
      if (runs[0]) {
        await loadRun(runs[0].runId, signal)
        setView("replay")
      }
      if (abort.signal.aborted) return
      const previous = drafts.get(source.id)
      setConfig(previous?.base ?? saved)
      setDraft(previous?.draft ?? draftFrom(saved.spaces.length ? saved.spaces : source.suggestedSpaces))
      if (previous) setView("calibration")
      setOccupancy(current)
      setHistory(runs)
      setNetworkError(null)
    }
    load().catch(error => {
      if (abort.signal.aborted) return
      if (isGone(error)) onGone(source.id)
      else setNetworkError(errorKey(error))
    })
    return () => abort.abort()
  }, [query, source, loadRun, attempt, drafts, onGone])

  useEffect(() => {
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    const abort = new AbortController()
    const refresh = async () => {
      const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(4000)])
      try {
        const current = await request<Occupancy>("/occupancy" + query, { signal })
        if (!stopped) { setOccupancy(current); setNetworkError(null) }
      } catch (error) {
        if (!stopped && isGone(error)) onGone(source.id)
        else if (!stopped) setNetworkError(errorKey(error))
      } finally {
        if (!stopped) timer = setTimeout(refresh, 2500)
      }
    }
    if (config) timer = setTimeout(refresh, 2500)
    return () => { stopped = true; abort.abort(); clearTimeout(timer) }
  }, [config, query, source.id, onGone])

  if (!config || !occupancy) return <section className="panel">
    <p role={networkError ? "alert" : "status"}>{t(networkError ? "loadError" : "loading")}</p>
    {networkError && <button onClick={() => setAttempt(attempt + 1)}>{t("retry")}</button>}
  </section>

  const savedConfig = config
  const coordinates = parseDraft(draft)
  const dirty = JSON.stringify(coordinates) !== JSON.stringify(savedConfig.spaces)
  const preview = view === "calibration" || !active
  const outline = preview ? coordinates : active.detail.calibration
  const readings: Record<string, State> = {}
  if (active && !preview) {
    for (const event of active.detail.events) {
      if (event.frame > frame) break
      readings[event.spaceId] = event.state
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy("save")
    setNotice(null)
    try {
      const saved = await request<Calibration>("/spaces", { body: {
        sourceId: source.id, expectedVersion: savedConfig.configVersion, spaces: coordinates,
      } })
      if (drafts.get(source.id)?.draft === draft) drafts.delete(source.id)
      setConfig(saved)
      setDraft(draftFrom(saved.spaces))
      setLatest(null)
      setOccupancy(await request<Occupancy>("/occupancy" + query))
      setNotice({ key: "saved", alert: false, version: saved.configVersion })
    } catch (error) {
      if (isGone(error)) onGone(source.id)
      else setNotice({ key: errorKey(error), alert: true })
    } finally { setBusy(null) }
  }

  async function runClip() {
    if (!model) return
    setBusy("run")
    setNotice(null)
    try {
      const result = await request<Run>("/runs", { body: {
        sourceId: source.id, configVersion: savedConfig.configVersion, modelVersion: model,
      } })
      await loadRun(result.runId)
      setView("replay")
      const [current, runs] = await Promise.all([
        request<Occupancy>("/occupancy" + query), request<Run[]>("/runs" + query),
      ])
      setOccupancy(current)
      setHistory(runs)
      setFrame(Math.max(0, source.frames - 1))
    } catch (error) {
      if (isGone(error)) onGone(source.id)
      else setNotice({ key: errorKey(error), alert: true })
    } finally { setBusy(null) }
  }

  async function checkModels() {
    setCheckingModels(true)
    setNotice(null)
    try { await refreshCatalog() }
    catch (error) { setNotice({ key: errorKey(error), alert: true }) }
    finally { setCheckingModels(false) }
  }

  async function selectRun(id: string) {
    setBusy("review")
    try { await loadRun(id); setFrame(Math.max(0, source.frames - 1)); setView("replay") }
    catch (error) { setNotice({ key: errorKey(error), alert: true }) }
    finally { setBusy(null) }
  }

  async function inspectLatest() {
    try { setLatest(await request<Calibration>("/spaces" + query)) }
    catch (error) { setNotice({ key: errorKey(error), alert: true }) }
  }

  function updateDraft(value: DraftBay[]) {
    drafts.set(source.id, { base: savedConfig, draft: value })
    setDraft(value)
    setView("calibration")
  }

  function applyVersion(version: Calibration, keep: boolean) {
    setConfig(version)
    if (keep) drafts.set(source.id, { base: version, draft })
    else {
      drafts.delete(source.id)
      setDraft(draftFrom(version.spaces))
      setSelected(0)
    }
    setLatest(null)
    setNotice(null)
  }

  function finishDrawing() {
    if (drawingPoints.length < 3 || draft.length >= 256) return
    const nextId = nextBayId(draft)
    const poly: [string, string][] = drawingPoints.slice(0, 8).map(([x, y]) => [clampCoord(x), clampCoord(y)])
    updateDraft([...draft, { spaceId: nextId, polygon: poly }])
    setSelected(draft.length)
    setDrawingPoints([])
    setDrawMode("select")
  }

  function moveVertex(spaceId: string, vertexIndex: number, pt: [number, number]) {
    updateDraft(draft.map(item => item.spaceId !== spaceId ? item : {
      ...item,
      polygon: item.polygon.map((pair, idx) => idx === vertexIndex ? [clampCoord(pt[0]), clampCoord(pt[1])] : pair),
    }))
  }

  function nudgeSelected(spaceId: string, dx: number, dy: number) {
    updateDraft(draft.map(item => item.spaceId !== spaceId ? item : {
      ...item, polygon: nudgePolygon(item.polygon, dx, dy),
    }))
  }

  function jump(index: number, bay: string) {
    setFrame(index)
    setView("replay")
    setReviewBay(bay)
    cameraHeading.current?.focus()
  }

  return <>
    <Summary occupancy={occupancy} offline={!!networkError} />
    <div className="work-grid">
      <section className="panel camera-panel" aria-labelledby="camera-title">
        <div className="panel-heading">
          <h2 id="camera-title" tabIndex={-1} ref={cameraHeading}>{t("camera")}</h2>
          <span className="muted">{preview ? t("preview") : t("activeSnapshot")}</span>
        </div>
        {active && <div className="actions">
          <button type="button" className="quiet" aria-pressed={preview} onClick={() => setView("calibration")}>
            {t("preview")}</button>
          <button type="button" className="quiet" aria-pressed={!preview} onClick={() => setView("replay")}>
            {t("snapshot")}</button>
        </div>}
        <Camera source={source} frame={frame} spaces={outline} readings={readings}
          selected={preview ? draft[selected]?.spaceId : reviewBay}
          interactive={preview}
          drawMode={drawMode}
          drawingPoints={drawingPoints}
          onSelectBay={id => {
            const idx = draft.findIndex(item => item.spaceId === id)
            if (idx !== -1) setSelected(idx)
          }}
          onAddDrawPoint={pt => setDrawingPoints(curr => curr.length >= 8 ? curr : [...curr, pt])}
          onFinishDrawing={finishDrawing}
          onCancelDrawing={() => { setDrawingPoints([]); setDrawMode("select") }}
          onUndoDrawPoint={() => setDrawingPoints(curr => curr.slice(0, -1))}
          onMoveVertex={moveVertex}
          onNudgeBay={nudgeSelected} />
        {source.frames > 1 ? <label className="frame-range">
          <span>{t("runFrame", { frame: frame + 1, max: source.frames })}</span>
          <input type="range" aria-label={t("frameInput")} min={0} max={source.frames - 1} value={frame}
            onChange={event => setFrame(Number(event.target.value))} />
        </label> : <p className="muted source-note">{t("photoView", { width: source.width, height: source.height })}</p>}
        <p className="muted source-note">{source.attribution ?? t("sourceAttribution")}</p>
        <ul className="bay-list">
          {(active && !preview ? outline : occupancy.spaces).map(space => {
            const current = occupancy.spaces.find(entry => entry.spaceId === space.spaceId)
            return <li key={space.spaceId}><span>{t("bay", { space: space.spaceId })}</span>
              <StateMark state={readings[space.spaceId] ?? (networkError ? "UNKNOWN" : current?.state ?? "UNKNOWN")} />
              {!preview && frame === source.frames - 1 && active?.detail.spaces.find(
                item => item.spaceId === space.spaceId && item.confidence !== null
              )?.confidence !== undefined && <small className="muted">{t("confidence")}{" "}
                {percent(active.detail.spaces.find(item => item.spaceId === space.spaceId)?.confidence ?? 0)}
              </small>}
            </li>
          })}
        </ul>
        <div className="run-controls">
          <div className="model-control">
            <label htmlFor="model-select">{t("inference")}</label>
            <select id="model-select" value={model ?? ""} disabled={!!busy || !model}
              onChange={event => setModel(event.target.value)}>
              {models.length === 0 && <option value="">{t("noCompatibleModel")}</option>}
              {models.map(value => <option key={value} value={value}>{t(value as Key)}</option>)}
            </select>
          </div>
          <button type="button" disabled={!!busy || !model || dirty || !savedConfig.configVersion}
            onClick={() => void runClip()}>
            {t(busy === "run" ? "working" : "run")}</button>
        </div>
        {(dirty || !savedConfig.configVersion) && <p className="muted">{t("saveFirst")}</p>}
        <ModelHelp catalog={catalog} source={source} checking={checkingModels} retry={() => void checkModels()}
          blocked={!model || notice?.key === "modelUnavailable" || notice?.key === "referenceMissingNote"}
          showSample={showSample} />
      </section>
      <section className="panel calibration-panel" id="calibration" aria-labelledby="calibration-title">
        <div className="panel-heading"><h2 id="calibration-title">{t("calibration")}</h2>
          <span className="revision">{savedConfig.configVersion
            ? t("config", { version: savedConfig.configVersion }) : t("unversioned")}</span></div>
        <p className="muted">{t("draftHelp")}</p>
        <form onSubmit={save}>
          <CalibrationEditor source={source} draft={draft} selected={selected}
            select={index => { setSelected(index); setView("calibration") }}
            disabled={!!busy} update={updateDraft}
            drawMode={drawMode}
            onStartDraw={() => { setDrawingPoints([]); setDrawMode("draw"); setView("calibration") }}
            onFinishDraw={finishDrawing}
            onCancelDraw={() => { setDrawingPoints([]); setDrawMode("select") }}
            onUndoDraw={() => setDrawingPoints(curr => curr.slice(0, -1))}
            canFinishDraw={drawingPoints.length >= 3} />
          <div className="actions">
            {source.suggestedSpaces.length > 0 && <button type="button" className="quiet" disabled={!!busy} onClick={() => {
              updateDraft(draftFrom(source.suggestedSpaces)); setSelected(0)
            }}>{t("useSuggested")}</button>}
            <button type="submit" disabled={!!busy || !dirty || !draft.length}>{t("save")}</button>
          </div>
        </form>
        {notice && <div className="notice" role={notice.alert ? "alert" : "status"}>
          {t(notice.key, { version: notice.version ?? 0 })}
          {notice.key === "conflict" && <button type="button" className="quiet" onClick={() => void inspectLatest()}>
            {t("reloadVersion")}</button>}
        </div>}
        {latest && <div className="notice">
          <p>{t("serverVersion", { version: latest.configVersion, bays: latest.spaces.map(s => s.spaceId).join(", ") })}</p>
          <div className="actions">
            <button type="button" className="quiet" onClick={() => applyVersion(latest, false)}>{t("useLatest")}</button>
            <button type="button" className="quiet" onClick={() => applyVersion(latest, true)}>
              {t("keepDraft", { version: latest.configVersion })}</button>
          </div>
        </div>}
      </section>
    </div>
    <section id="history" className="panel history-panel" aria-labelledby="history-title">
      <h2 id="history-title">{t("history")}</h2>
      {active && history.length ? <>
        <div className="history-top">
          <label>{t("currentRun")}<select value={active.detail.runId} disabled={!!busy}
            onChange={event => void selectRun(event.target.value)}>
            {history.map(item => <option key={item.runId} value={item.runId}>{t("runOption", {
              model: t(item.modelVersion as Key), version: item.configVersion, time: formattedTime(item.completedAtUtc),
            })}</option>)}
          </select></label>
          <div><strong>{t("snapshot")}</strong><p>{t("snapshotCounts", {
            occupied: active.detail.occupied, free: active.detail.free, unknown: active.detail.unknown,
          })}</p></div>
        </div>
        <Comparison runs={history} version={savedConfig.configVersion} />
      </> : <p className="muted">{t("historyEmpty")}</p>}
    </section>
    {active && <Review key={active.detail.runId} detail={active.detail} evidence={active.evaluation}
      frame={frame} frameFps={source.fps} selectedBay={reviewBay} selectBay={setReviewBay} jump={jump} reload={loadRun} />}
  </>
}
