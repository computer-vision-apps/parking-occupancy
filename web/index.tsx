import { useCallback, useEffect, useRef, useState } from "react"
import { createRoot } from "react-dom/client"
import type { Source } from "./api"
import { Benchmark } from "./Benchmark"
import { useCatalog } from "./catalog"
import { loadContent, minutes, t, type Key } from "./content"
import { UploadForm } from "./Upload"
import { Workspace, type DraftSession } from "./Workspace"
import "./parking.css"

function App() {
  const { catalog, status, verify, setCatalog } = useCatalog()
  const [active, setActive] = useState("")
  const [drafts] = useState(() => new Map<string, DraftSession>())
  const sourceSelect = useRef<HTMLSelectElement>(null)
  const focusSource = useRef(false)
  const [vanished, setVanished] = useState(false)

  const handleGone = useCallback((sourceId: string) => {
    drafts.delete(sourceId)
    setVanished(true)
    setCatalog(curr => curr && { ...curr, sources: curr.sources.filter(item => item.id !== sourceId) })
  }, [drafts, setCatalog])

  // Move focus only after the render that shows the control (retry and removal make their own control vanish).
  useEffect(() => {
    if (!focusSource.current || !sourceSelect.current) return
    focusSource.current = false
    sourceSelect.current.focus()
  }, [catalog, active])

  function handleUploaded(created: Source) {
    setVanished(false)
    setCatalog(curr => curr
      && { ...curr, sources: [created, ...curr.sources.filter(item => item.id !== created.id)] })
    setActive(created.id)
  }

  function handleRemoved(sourceId: string) {
    drafts.delete(sourceId)
    setVanished(false)
    focusSource.current = true
    setCatalog(curr => curr && { ...curr, sources: curr.sources.filter(item => item.id !== sourceId) })
  }

  async function reload() {
    focusSource.current = true
    try { await verify() } catch { focusSource.current = false }
  }

  const source = catalog?.sources.find(item => item.id === active) ?? catalog?.sources[0]
  // Pin the shown source, so a later catalog check cannot switch the view (for example to a newer upload).
  if (source && source.id !== active) setActive(source.id)
  const sourceBadgeKey: Key = source?.isUpload
    ? "sampleUpload"
    : source?.id.startsWith("pklot-") ? "sampleReal" : "sample"
  return <>
    <a className="skip" href="#main">{t("skip")}</a>
    <header className="masthead">
      <div className="content masthead-content">
        <a className="brand" href="#main"><span className="brand-mark" aria-hidden="true">P</span>{t("brand")}</a>
        <nav aria-label={t("overview")}>
          <a href="#calibration">{t("calibration")}</a>
          <a href="#history">{t("history")}</a>
          <a href="#evaluation">{t("evaluation")}</a>
        </nav>
      </div>
    </header>
    {catalog?.mode === "demo" && <div className="demo-banner" role="region" aria-label={t("demoBannerLabel")}>
      <div className="content">{t("demoBannerText", { time: minutes(catalog.demoTtlMinutes ?? 0) })}</div>
    </div>}
    <main id="main" tabIndex={-1} className="content">
      <div className="page-heading">
        <div>{source && <span className="source-tag">{t(sourceBadgeKey)}</span>}
          <h1>{t("site")}</h1><p>{t("subtitle")}</p>
        </div>
        {catalog && catalog.sources.length > 0 && <label className="source-select">{t("sourceLabel")}
          <select ref={sourceSelect} value={source?.id ?? ""} onChange={event => {
            setVanished(false)
            setActive(event.target.value)
          }}>
            {catalog.sources.map(item => <option key={item.id} value={item.id}>
              {t("sourceOption", { condition: t(item.condition as Key), id: item.id })}
            </option>)}
          </select>
        </label>}
      </div>
      {vanished && <p className="notice upload-panel" role="status">{t("uploadVanished")}</p>}
      <UploadForm catalog={catalog} status={status} verify={verify} selected={source}
        onUploaded={handleUploaded} onRemoved={handleRemoved} />
      {source && catalog ? <Workspace key={source.id} source={source} catalog={catalog} drafts={drafts}
        refreshCatalog={async () => { await verify() }} onGone={handleGone}
        showSample={source.id !== "three-bay" && catalog.sources.some(item => item.id === "three-bay") ? () => {
          setActive("three-bay")
          sourceSelect.current?.focus()
        } : undefined} />
        : !catalog && <section className="panel">
          <p role={status === "unverified" ? "alert" : "status"}>
            {t(status === "unverified" ? "loadError" : "loading")}</p>
          {status === "unverified" && <button type="button" onClick={() => void reload()}>{t("retry")}</button>}
        </section>}
      <Benchmark />
    </main>
  </>
}

void loadContent().then(() => {
  document.title = t("title")
  const root = document.getElementById("root")
  if (root) createRoot(root).render(<App />)
})
