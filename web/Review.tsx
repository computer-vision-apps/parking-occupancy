import { useEffect, useState } from "react"
import { states, type State, type Run, type RunDetail, type Evaluation, type Fraction } from "./api"
import { errorKey, request } from "./api"
import { formattedTime, percent, seconds, t, type Key } from "./content"
import { symbols } from "./Camera"

export function StateMark({ state }: { state: State }) {
  return <span className={"state " + state.toLowerCase()}><span aria-hidden="true">{symbols[state]} </span>{t(state)}</span>
}

function Metric({ label, fraction }: { label: Key; fraction: Fraction }) {
  return <div><dt>{t(label)}</dt><dd>{fraction.denominator
    ? percent(fraction.count / fraction.denominator) : t("noScore")} <small>{t("countPair", fraction)}</small></dd></div>
}

function Table({ title, headings, children }: {
  title: Key; headings: Key[]; children: React.ReactNode
}) {
  return <div className="table-scroll" tabIndex={0} role="region" aria-label={t(title)}>
    <table>
      <caption>{t(title)}</caption>
      <thead><tr>{headings.map(key => <th key={key} scope="col">{t(key)}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  </div>
}

function TrialSummary({ trials }: { trials: { seconds: number | null }[] }) {
  const hits = trials.flatMap(trial => trial.seconds === null ? [] : [seconds(trial.seconds)])
  return t("detected", { hit: hits.length, total: trials.length, delays: hits.join(", ") || t("noDelays") })
}

function EvaluationPanel({ evidence, jump, fps }: {
  evidence: Evaluation; jump: (index: number, bay: string) => void; fps: number
}) {
  if (!evidence.available) return <p className="muted">{t("unmatched")}</p>
  return <>
    <dl className="metrics" aria-label={t("metrics")}>
      <Metric label="falseVacancy" fraction={evidence.falseVacancy} />
      <Metric label="unknownCoverage" fraction={evidence.unknownCoverage} />
      <Metric label="precision" fraction={evidence.occupiedPrecision} />
      <Metric label="recall" fraction={evidence.occupiedRecall} />
    </dl>
    <Table title="matrix" headings={["actual", ...states]}>
      {states.map(actual => <tr key={actual}><th scope="row">{t(actual)}</th>
        {states.map(estimated => <td key={estimated}>{evidence.confusion[actual][estimated]}</td>)}
      </tr>)}
    </Table>
    <Table title="delay" headings={["stage", "arrivals", "departures"]}>
      {([["raw", evidence.rawDelay], ["smoothed", evidence.smoothedDelay]] as const).map(([key, delay]) =>
        <tr key={key}><th scope="row">{t(key)}</th><td><TrialSummary trials={delay.arrival} /></td>
          <td><TrialSummary trials={delay.departure} /></td></tr>)}
    </Table>
    {evidence.failures.length > 0 ? <details>
      <summary>{t("examples")} ({evidence.failures.length})</summary>
      <ul className="disagreements">{evidence.failures.map(issue => <li key={issue.frame + issue.spaceId}>
        <button className="quiet" type="button" onClick={() => jump(issue.frame, issue.spaceId)}>
          {t("frameJump", { time: seconds(issue.frame / fps), bay: issue.spaceId })}
        </button>
        <span>{t(issue.expected)} → {t(issue.state)} · {t(issue.reason)}</span>
      </li>)}</ul>
    </details> : <p className="muted">{t("noneFound")}</p>}
  </>
}

export function Review({ detail, evidence, frame, frameFps, selectedBay, selectBay, jump, reload }: {
  detail: RunDetail; evidence: Evaluation; frame: number; frameFps: number; selectedBay: string
  selectBay: (bay: string) => void; jump: (index: number, bay: string) => void; reload: (id: string) => Promise<void>
}) {
  const [filter, setFilter] = useState("")
  const [label, setLabel] = useState<State>("UNKNOWN")
  const [notice, setNotice] = useState<Key | null>(null)
  const [busy, setBusy] = useState(false)
  const events = filter ? detail.events.filter(event => event.spaceId === filter) : detail.events

  async function correct() {
    setBusy(true)
    setNotice(null)
    try {
      await request("/runs/" + detail.runId + "/corrections", {
        body: { frame, spaceId: selectedBay, label },
      })
      await reload(detail.runId)
      setNotice("correctionSaved")
    } catch (error) {
      setNotice(errorKey(error))
    } finally {
      setBusy(false)
    }
  }

  return <div className="review-grid">
    <section className="panel" aria-labelledby="timeline-title">
      <div className="panel-heading">
        <h2 id="timeline-title">{t("eventHeading")}</h2>
        <label>{t("showBay")}
          <select value={filter} onChange={event => setFilter(event.target.value)}>
            <option value="">{t("showAll")}</option>
            {detail.calibration.map(space => <option key={space.spaceId}>{space.spaceId}</option>)}
          </select>
        </label>
      </div>
      <Table title="eventHeading" headings={["time", "space", "state", "confidence"]}>
        {events.map(event => <tr key={event.eventId}>
          <td><button type="button" className="quiet" onClick={() => jump(event.frame, event.spaceId)}
            aria-label={t("frameJump", { time: seconds(event.seconds), bay: event.spaceId })}>
            {seconds(event.seconds)}</button></td>
          <td>{event.spaceId}</td><td><StateMark state={event.state} /></td>
          <td>{event.confidence === null ? t("noScore") : percent(event.confidence)}</td>
        </tr>)}
      </Table>
    </section>
    <section className="panel" aria-labelledby="clip-evaluation-title">
      <h2 id="clip-evaluation-title">{t("clipEvaluation")}</h2>
      <EvaluationPanel evidence={evidence} jump={jump} fps={frameFps} />
    </section>
    <section className="panel correction" aria-labelledby="correction-title">
      <h2 id="correction-title">{t("correction")}</h2>
      <p className="muted">{t("correctionHelp")}</p>
      <form onSubmit={event => { event.preventDefault(); void correct() }}>
        <fieldset disabled={busy}>
          <div className="form-pair">
            <label>{t("space")}
              <select value={selectedBay} onChange={event => selectBay(event.target.value)}>
                {detail.calibration.map(space => <option key={space.spaceId}>{space.spaceId}</option>)}
              </select>
            </label>
            <label>{t("label")}
              <select value={label} onChange={event => setLabel(states.find(state => state === event.target.value) ?? "UNKNOWN")}>
                {states.map(state => <option key={state} value={state}>{t(state)}</option>)}
              </select>
            </label>
          </div>
          <button type="submit">{t("recordCorrection")}</button>
        </fieldset>
      </form>
      {notice && <p role={notice === "correctionSaved" ? "status" : "alert"}>{t(notice)}</p>}
      {detail.corrections.length ? <ul className="corrections">
        {detail.corrections.map(review => <li key={review.frame + review.spaceId + review.label}>
          {seconds(review.frame / frameFps)} · {t("bay", { space: review.spaceId })} · {t(review.label)} · {formattedTime(review.atUtc)}
        </li>)}
      </ul> : <p className="muted">{t("noCorrections")}</p>}
    </section>
  </div>
}

export function Comparison({ runs, version }: { runs: Run[]; version: number }) {
  const samples = runs.filter(run => run.configVersion === version).slice(0, 2)
  const [evidence, setEvidence] = useState<{ run: Run; result: Evaluation }[]>([])
  const [error, setError] = useState<Key | null>(null)
  useEffect(() => {
    const abort = new AbortController()
    const signal = AbortSignal.any([abort.signal, AbortSignal.timeout(5000)])
    const current = runs.filter(run => run.configVersion === version).slice(0, 2)
    Promise.all(current.map(async run => ({
      run, result: await request<Evaluation>("/runs/" + run.runId + "/evaluation", { signal }),
    }))).then(data => { setEvidence(data); setError(null) }).catch(issue => {
      if (!abort.signal.aborted) {
        setEvidence([])
        setError(errorKey(issue))
      }
    })
    return () => abort.abort()
  }, [runs, version])
  if (error) return <p role="alert">{t(error)}</p>
  if (samples.length < 2) return <p className="muted">{t("compareEmpty")}</p>
  if (evidence.length !== 2) return <p role="status">{t("loading")}</p>
  const fraction = (value: Fraction) => t("countPair", value)
  return <Table title="comparison" headings={["model", "falseVacancy", "unknownCoverage", "latency"]}>
    {evidence.map(({ run, result }) => <tr key={run.runId}>
      <th scope="row">{t(run.modelVersion as Key)}</th>
      <td>{result.available ? fraction(result.falseVacancy) : t("noScore")}</td>
      <td>{result.available ? fraction(result.unknownCoverage) : t("noScore")}</td>
      <td>{t("milliseconds", { value: run.performance.p95Ms })}</td>
    </tr>)}
  </Table>
}
