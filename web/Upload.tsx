import { useEffect, useRef, useState } from "react"
import type { FormEvent } from "react"
import { errorKey, removeUpload, uploadMedia, type Catalog, type Source } from "./api"
import { canEstimateUploads, uploadHandlingChanged, type Verification } from "./catalog"
import { minutes, t, type Key } from "./content"

type Props = {
  catalog: Catalog | null; status: Verification; verify: () => Promise<Catalog | null>; selected?: Source
  onUploaded: (source: Source) => void; onRemoved: (sourceId: string) => void
}

function RemoveUpload({ source, onRemove }: { source: Source; onRemove: () => Promise<void> }) {
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Key | null>(null)
  const start = useRef<HTMLButtonElement>(null)
  const keep = useRef<HTMLButtonElement>(null)
  const asked = useRef(false)

  useEffect(() => {
    if (confirming) keep.current?.focus()
    else if (asked.current) start.current?.focus()
    asked.current = confirming
  }, [confirming])

  async function remove() {
    setBusy(true)
    setError(null)
    try {
      await onRemove()
    } catch (failure) {
      setError(errorKey(failure))
      setBusy(false)
    }
  }

  return <div className="remove-upload">
    <p>{t("uploadSelected", { id: source.id })}</p>
    {confirming ? <>
      <p>{t("removeQuestion")}</p>
      <div className="actions">
        <button ref={keep} type="button" className="quiet" disabled={busy} onClick={() => setConfirming(false)}>
          {t("removeKeep")}</button>
        <button type="button" disabled={busy} onClick={() => void remove()}>{t("removeConfirm")}</button>
      </div>
    </> : <div className="actions">
      <button ref={start} type="button" className="quiet" onClick={() => setConfirming(true)}>{t("removeUpload")}</button>
    </div>}
    {error && <p className="notice" role="alert">{t(error)}</p>}
  </div>
}

export function UploadForm({ catalog, status, verify, selected, onUploaded, onRemoved }: Props) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Key | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const refocus = useRef(false)
  const ready = status === "verified" && catalog !== null

  // The file picker is focusable again only after the render that re-enables it.
  useEffect(() => {
    if (!refocus.current || !ready) return
    refocus.current = false
    inputRef.current?.focus()
  }, [ready, catalog])

  async function check() {
    setError(null)
    refocus.current = true
    try {
      await verify()
    } catch {
      refocus.current = false // The paused notice stays and explains why.
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!ready || busy) return
    const list = inputRef.current?.files
    setMessage(null)
    if (!list || list.length === 0) {
      setError("uploadNothingChosen")
      inputRef.current?.focus()
      return
    }
    setBusy(true)
    setError(null)
    try {
      let current: Catalog | null
      // Nothing is sent until the server has just confirmed what the user was told.
      try { current = await verify() } catch { return }
      if (!current) return
      if (uploadHandlingChanged(catalog, current)) {
        setError("uploadHandlingChanged")
        return
      }
      const files = Array.from(list).sort((a, b) => a.name.localeCompare(b.name))
      const created = await uploadMedia(files)
      setMessage(t("uploadSuccess", { width: created.width, height: created.height, frames: created.frames }))
      if (inputRef.current) inputRef.current.value = ""
      onUploaded(created)
    } catch (failure) {
      setError(errorKey(failure))
    } finally {
      setBusy(false)
    }
  }

  async function remove(sourceId: string) {
    setError(null)
    setMessage(null)
    await removeUpload(sourceId)
    setMessage(t(catalog?.mode === "demo" ? "uploadRemovedDemo" : "uploadRemoved"))
    onRemoved(sourceId)
  }

  const describedBy = "upload-handling" + (error ? " upload-error" : "")
  return <section className="panel upload-panel" aria-labelledby="upload-title">
    <h2 id="upload-title">{t("uploadTitle")}</h2>
    {ready
      ? <p className="muted" id="upload-handling">{catalog.mode === "demo"
        ? t("uploadDemoRetention", { time: minutes(catalog.demoTtlMinutes ?? 0) }) : t("uploadLocalRetention")}</p>
      : <p id="upload-handling" role={status === "checking" ? "status" : undefined}>
        {t(status === "checking" ? "uploadChecking" : "uploadPaused")}</p>}
    {status === "unverified" && catalog && <div className="actions">
      <button type="button" className="quiet" onClick={() => void check()}>{t("uploadCheckAgain")}</button>
    </div>}
    {ready && !canEstimateUploads(catalog) && <div className="notice">
      <p>{t("uploadNoModel")}</p>
      <button type="button" className="quiet" disabled={busy} onClick={() => void check()}>
        {t("uploadCheckModels")}</button>
    </div>}
    <form className="upload-form" noValidate onSubmit={event => void submit(event)}>
      <label className="upload-field">{t("uploadChoose")}
        <input ref={inputRef} type="file" multiple
          accept=".png,.jpg,.jpeg,.mp4,.webm,image/png,image/jpeg,video/mp4,video/webm"
          aria-describedby={describedBy} aria-invalid={error === "uploadNothingChosen" || undefined}
          onChange={() => setError(null)} disabled={busy || !ready} />
      </label>
      <button type="submit" disabled={busy || !ready}>{t(busy ? "uploading" : "uploadSubmit")}</button>
    </form>
    {error && <p id="upload-error" className="notice" role="alert">{t(error)}</p>}
    {message && <p className="muted" role="status">{message}</p>}
    {selected?.isUpload && <RemoveUpload key={selected.id} source={selected} onRemove={() => remove(selected.id)} />}
  </section>
}
