import type { Catalog, Source } from "./api"
import { t, type Key } from "./content"

export function usableModel(models: string[], source: Source) {
  const trained = models.find(id => id !== "reference-v1")
  return source.hasReference === false && trained ? trained : models[0] ?? "reference-v1"
}

export function ModelHelp({ catalog, source, model }: { catalog: Catalog; source: Source; model: string }) {
  const missing = (catalog.modelStatus ?? []).filter(item => item.state !== "available")
  return <div className="model-help">
    {model === "reference-v1" && source.hasReference === false && <p role="note">{t("referenceMissingNote")}</p>}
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
