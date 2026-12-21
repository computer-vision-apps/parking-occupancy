import recorded from "../assets/samples/pklot-ufpr04-sunny-recorded.json"
import type { Catalog, Source } from "./api"
import { t, type Key } from "./content"

export function compatibleModels(models: string[], source: Pick<Source, "hasReference">) {
  const compatible = models.filter(id => id !== "reference-v1" || source.hasReference === true)
  const preferred = source.hasReference ? "reference-v1" : "cnn-mobilenetv3-v1"
  return compatible.sort((a, b) => Number(b === preferred) - Number(a === preferred))
}

function RecordedSample({ source }: { source: Source }) {
  if (source.isUpload || source.id !== recorded.sourceId || source.sampleHash !== recorded.photoSha256) return null
  const bays = Object.entries(recorded.bays)
  return <details>
    <summary>{t("recordedSampleTitle")}</summary>
    <p>{t("recordedSampleDescription")}</p>
    <p><strong>{t("snapshotCounts", {
      occupied: bays.filter(([, state]) => state === "OCCUPIED").length,
      free: bays.filter(([, state]) => state === "FREE").length,
      unknown: bays.filter(([, state]) => state === "UNKNOWN").length,
    })}</strong></p>
    <ul>{bays.map(([id, state]) => <li key={id}>{t("recordedBay", {
      bay: t("bay", { space: id }), state: t(state as Key),
    })}</li>)}</ul>
  </details>
}

export function ModelHelp({ catalog, source, blocked, checking, retry, showSample }: {
  catalog: Catalog; source: Source; blocked: boolean; checking: boolean; retry: () => void; showSample?: () => void
}) {
  const missing = catalog.modelStatus.filter(item => item.state !== "available")
  return <div className="model-help">
    {blocked && <>
      <p role="note">{t(source.hasReference ? "modelUnavailable" : "referenceMissingNote")}</p>
      <RecordedSample source={source} />
      <div className="actions">
        {showSample && <button type="button" className="quiet" onClick={showSample}>{t("tryThreeBay")}</button>}
        <button type="button" className="quiet" disabled={checking} onClick={retry}>
          {t(checking ? "checkingModels" : "checkModels")}</button>
      </div>
    </>}
    {!source.hasReference && <p className="muted">{t("modelSuitability")}</p>}
    {missing.length > 0 && <details>
      <summary>{t("modelsMissingTitle", { count: missing.length })}</summary>
      <ul>{missing.map(item => <li key={item.modelId}>
        <strong>{t(item.modelId as Key)}</strong>{" "}
        {item.state === "refused" ? t("modelRefused") : t(item.method === "download" ? "modelDownload" : "modelTrain")}
        <ol>{item.acquire.map(command => <li key={command}><code>{command}</code></li>)}</ol>
      </li>)}</ul>
      <p className="muted">{t("modelsMissingFooter")}</p>
    </details>}
  </div>
}
