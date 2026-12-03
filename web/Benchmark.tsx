import { useEffect, useState } from "react"
import { errorKey, request, states, type RealEvaluationBundle, type SplitSummary } from "./api"
import { percent, seconds, t, type Key } from "./content"

function ScrollTable({ label, caption, headings, children }: {
  label: string; caption: string; headings: string[]; children: React.ReactNode
}) {
  return <div className="table-scroll" tabIndex={0} role="region" aria-label={label}>
    <table>
      <caption>{caption}</caption>
      <thead><tr>{headings.map(h => <th key={h} scope="col">{h}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  </div>
}

function modelLabel(id: string): string {
  return t(id as Key)
}

function interval(value: number, range: [number, number]) {
  return `${percent(value)} (${percent(range[0])}–${percent(range[1])})`
}

function called(summary: SplitSummary) {
  return `${percent(summary.falseVacancyRate)} (${summary.falseVacancyCount.toLocaleString()}/` +
    `${summary.trueOccupiedCount.toLocaleString()})`
}

export function Benchmark() {
  const [bundle, setBundle] = useState<RealEvaluationBundle | null>(null)
  const [error, setError] = useState<Key | null>(null)
  const [tab, setTab] = useState<"real" | "synthetic">("real")
  const [selectedModel, setSelectedModel] = useState("cnn-mobilenetv3-v1")

  useEffect(() => {
    const abort = new AbortController()
    const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(5000)])
    request<RealEvaluationBundle>("/evaluation/real", { signal })
      .then(data => {
        setBundle(data)
        const ids = Object.keys(data.real.models)
        if (!ids.includes("cnn-mobilenetv3-v1") && ids[0]) setSelectedModel(ids[0])
        setError(null)
      })
      .catch(err => {
        if (!abort.signal.aborted) setError(errorKey(err))
      })
    return () => abort.abort()
  }, [])

  const real = bundle?.real
  const modelIds = real ? Object.keys(real.models) : []
  const activeModelId = real && real.models[selectedModel] ? selectedModel : (modelIds[0] ?? "")
  const activeReport = real && activeModelId ? real.models[activeModelId] : undefined
  const synth = bundle?.synthetic

  return <section id="evaluation" className="panel history-panel" aria-labelledby="evaluation-title">
    <div className="panel-heading">
      <h2 id="evaluation-title">{t("evaluation")}</h2>
      <div className="actions" role="group" aria-label={t("evaluation")}>
        <button type="button" aria-pressed={tab === "real"}
          className={tab === "real" ? "" : "quiet"} onClick={() => setTab("real")}>
          {t("evalRealTab")}
        </button>
        {synth && <button type="button" aria-pressed={tab === "synthetic"}
          className={tab === "synthetic" ? "" : "quiet"} onClick={() => setTab("synthetic")}>
          {t("evalSyntheticTab")}
        </button>}
      </div>
    </div>

    {error && <p className="muted" role="status">{t(error)}</p>}
    {!bundle && !error && <p className="muted" role="status">{t("loading")}</p>}

    {real && tab === "real" && <>
      <p className="muted">{t("evalSplitSummary", {
        dataset: real.dataset,
        trainLots: real.splits.trainLots.join(" + "),
        crossLot: real.splits.crossLotHoldout,
        images: (real.splits.inDomainImagesEvaluated + real.splits.crossLotImagesEvaluated).toLocaleString(),
        bays: Object.values(real.splits.lots).reduce((sum, lot) => sum + lot.bays, 0).toLocaleString(),
        days: Object.values(real.splits.lots).reduce((sum, lot) => sum + lot.days, 0),
      })}</p>

      <ScrollTable label={t("evalDataTable")} caption={t("evalDataTable")} headings={[
        t("evalLot"), t("evalRole"), t("evalImagesDays"), t("evalBays"),
      ]}>
        {Object.entries(real.splits.lots).map(([lot, facts]) => <tr key={lot}>
          <th scope="row">{lot}</th>
          <td>{t(real.splits.trainLots.includes(lot) ? "evalRoleTrain" : "evalRoleHeldOut")}</td>
          <td>{facts.images.toLocaleString()} / {facts.days}</td>
          <td>{facts.bays.toLocaleString()}</td>
        </tr>)}
      </ScrollTable>

      <ScrollTable label={t("evalOverviewTable")} caption={t("evalOverviewTable")} headings={[
        t("model"), t("evalInDomainF1"), t("evalCrossLotF1"), t("evalHeldOutFree"), t("evalLatencyBays"),
      ]}>
        {Object.entries(real.models).map(([id, r]) => {
          const speed = bundle?.latency?.models[id.replace("-untuned", "")]?.all
          return <tr key={id}>
            <th scope="row">{modelLabel(id)}</th>
            <td>{interval(r.overall.f1, r.overall.intervals.f1)}</td>
            <td>{interval(r.crossLot.f1, r.crossLot.intervals.f1)}</td>
            <td>{called(r.crossLot)}</td>
            <td>{speed ? `${speed.p50Ms} / ${speed.p95Ms}` : "–"}</td>
          </tr>
        })}
      </ScrollTable>

      {activeReport && <>
        <div className="form-pair">
          <label>{t("evalInspectModel")}
            <select value={activeModelId} onChange={e => setSelectedModel(e.target.value)}>
              {modelIds.map(id => <option key={id} value={id}>{modelLabel(id)}</option>)}
            </select>
          </label>
        </div>

        <div className="review-grid">
          <ScrollTable label={t("evalConfusionMatrix")} caption={t("evalConfusionMatrix")} headings={[t("actual"), ...states.map(s => t(s))]}>
            {states.map(actual => <tr key={actual}>
              <th scope="row">{t(actual)}</th>
              {states.map(pred => <td key={pred}>{activeReport.overall.confusion[actual][pred].toLocaleString()}</td>)}
            </tr>)}
          </ScrollTable>

          <ScrollTable label={t("evalWeatherTable")} caption={t("evalWeatherTable")} headings={[
            t("evalWeather"), t("evalImagesDays"), t("evalOccupiedBays"), t("evalF1"), t("falseVacancy"),
          ]}>
            {(Object.entries(activeReport.byWeather) as [string, SplitSummary | undefined][]).map(([weather, summary]) =>
              summary ? <tr key={weather}>
                <th scope="row">{weather}</th>
                <td>{summary.images.toLocaleString()} / {summary.days}</td>
                <td>{summary.trueOccupiedCount.toLocaleString()}</td>
                <td>{interval(summary.f1, summary.intervals.f1)}</td>
                <td>{called(summary)}</td>
              </tr> : null
            )}
          </ScrollTable>
        </div>

        <ScrollTable label={t("evalLotTable")} caption={t("evalLotTable")} headings={[
          t("evalLot"), t("evalImagesDays"), t("precision"), t("recall"), t("evalF1"), t("falseVacancy"),
        ]}>
          {(Object.entries(activeReport.byLot) as [string, SplitSummary | undefined][]).map(([lot, summary]) =>
            summary ? <tr key={lot}>
              <th scope="row">{lot}</th>
              <td>{summary.images.toLocaleString()} / {summary.days}</td>
              <td>{interval(summary.precision, summary.intervals.precision)}</td>
              <td>{interval(summary.recall, summary.intervals.recall)}</td>
              <td>{interval(summary.f1, summary.intervals.f1)}</td>
              <td>{called(summary)}</td>
            </tr> : null
          )}
        </ScrollTable>
      </>}

      {bundle?.latency && <>
        <ScrollTable label={t("evalLatencyTable")} caption={t("evalLatencyTable")} headings={[
          t("model"), t("evalLot"), t("evalBaysPerImage"), t("evalCpuRange"), t("evalMsPerBay"),
        ]}>
          {Object.entries(bundle.latency.models).flatMap(([id, report]) =>
            Object.entries(report.byLot).map(([lot, s]) => <tr key={id + lot}>
              <th scope="row">{modelLabel(id)}</th><td>{lot}</td><td>{s.medianBays}</td>
              <td>{s.p50Ms} / {s.p95Ms}</td><td>{s.msPerBay}</td>
            </tr>))}
        </ScrollTable>
        <p className="muted">{t("evalLatencyNote", { workload: bundle.latency.workload })}</p>
      </>}

      {real.failureGallery && real.failureGallery.length > 0 && <div className="failure-section">
        <h3>{t("evalFailuresHeading")}</h3>
        <p className="muted">{t("evalFailuresNote")}</p>
        <div className="failure-grid">
          {real.failureGallery.map(item => <article key={item.id} className="failure-card">
            <img src={"/media/failures/" + item.filename}
              alt={`${item.category} on ${item.lot} ${item.weather} bay ${item.spaceId}`}
              width={640} height={464} loading="lazy" />
            <div className="failure-body">
              <p><strong>{item.category}</strong></p>
              <p className="muted">{modelLabel(item.modelId)} · {item.lot} {item.weather} · {t("bay", { space: item.spaceId })}</p>
              <p className="muted">{t("evalExpectedVsPred", { expected: t(item.expected), predicted: t(item.predicted) })}</p>
              <p>{item.summary}</p>
              <p className="muted"><small>{item.attribution}</small></p>
            </div>
          </article>)}
        </div>
      </div>}
    </>}

    {synth && tab === "synthetic" && <>
      <div className="notice synthetic-banner">
        <p>{t("evalSynthNotice")}</p>
      </div>
      <ScrollTable label={t("evalSynthTable")} caption={synth.dataset} headings={[
        t("model"), t("evalCondition"), t("falseVacancy"), t("unknownCoverage"), t("arrivals"), t("departures"), t("evalComputeFps"),
      ]}>
        {Object.entries(synth.models).flatMap(([modelId, report]) =>
          Object.entries(report.conditions).map(([cond, c], idx) => <tr key={modelId + "-" + cond}>
            <th scope="row">{idx === 0 ? `${modelLabel(modelId)} (${report.p50Ms}/${report.p95Ms} ms)` : modelLabel(modelId)}</th>
            <td>{cond}</td>
            <td>{t("countPair", c.falseVacancy)}</td>
            <td>{t("countPair", c.unknownCoverage)}</td>
            <td>{c.smoothedDelay.arrival.delaysSeconds.map(v => seconds(v)).join(", ") || t("noDelays")}</td>
            <td>{c.smoothedDelay.departure.delaysSeconds.map(v => seconds(v)).join(", ") || t("noDelays")}</td>
            <td>{report.computeFps}</td>
          </tr>)
        )}
      </ScrollTable>
    </>}
  </section>
}
