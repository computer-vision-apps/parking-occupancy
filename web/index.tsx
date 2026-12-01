import { useEffect, useState } from "react"
import { createRoot } from "react-dom/client"
import { request, type Catalog, type Source } from "./api"
import { Benchmark } from "./Benchmark"
import { loadContent, t, type Key } from "./content"
import { UploadForm } from "./Upload"
import { Workspace, type DraftSession } from "./Workspace"
import "./parking.css"

function App() {
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [active, setActive] = useState("")
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [drafts] = useState(() => new Map<string, DraftSession>())

  useEffect(() => {
    const abort = new AbortController()
    const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(5000)])
    request<Catalog>("/catalog", { signal }).then(data => {
      setCatalog(data)
      setActive(current => current && data.sources.some(s => s.id === current) ? current : (data.sources[0]?.id ?? ""))
    }).catch(() => {
      if (!abort.signal.aborted) setFailed(true)
    })
    return () => abort.abort()
  }, [attempt])

  function handleUploaded(created: Source) {
    setCatalog(curr => curr
      ? { ...curr, sources: [created, ...curr.sources.filter(item => item.id !== created.id)] }
      : { width: created.width, height: created.height, fps: created.fps, frames: created.frames, models: ["reference-v1"], sources: [created] }
    )
    setActive(created.id)
  }

  const source = catalog?.sources.find(item => item.id === active) ?? catalog?.sources[0]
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
      <div className="content">{t("demoBannerText", { minutes: catalog.demoTtlMinutes ?? 15 })}</div>
    </div>}
    <main id="main" tabIndex={-1} className="content">
      <div className="page-heading">
        <div><span className="source-tag">{t(sourceBadgeKey)}</span>
          <h1>{t("site")}</h1><p>{t("subtitle")}</p>
        </div>
        {catalog && catalog.sources.length > 0 && <label className="source-select">{t("sourceLabel")}
          <select value={source?.id ?? ""} onChange={event => setActive(event.target.value)}>
            {catalog.sources.map(item => <option key={item.id} value={item.id}>
              {t("sourceOption", { condition: t(item.condition as Key), id: item.id })}
            </option>)}
          </select>
        </label>}
      </div>
      <UploadForm onUploaded={handleUploaded} />
      {source && catalog ? <Workspace key={source.id} source={source} catalog={catalog} drafts={drafts} />
        : <section className="panel">
          <p role={failed ? "alert" : "status"}>{t(failed ? "loadError" : "loading")}</p>
          {failed && <button type="button" onClick={() => { setFailed(false); setAttempt(attempt + 1) }}>{t("retry")}</button>}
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
