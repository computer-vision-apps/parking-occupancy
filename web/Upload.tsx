import { useRef, useState } from "react"
import type { FormEvent } from "react"
import { errorKey, uploadMedia, type Source } from "./api"
import { t, type Key } from "./content"

export function UploadForm({ onUploaded }: { onUploaded: (source: Source) => void }) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Key | null>(null)
  const [status, setStatus] = useState<string | null>(null)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const list = inputRef.current?.files
    if (!list || list.length === 0) return
    setBusy(true)
    setError(null)
    setStatus(null)
    try {
      const files = Array.from(list).sort((a, b) => a.name.localeCompare(b.name))
      const created = await uploadMedia(files)
      setStatus(t("uploadSuccess", { width: created.width, height: created.height, frames: created.frames }))
      if (inputRef.current) inputRef.current.value = ""
      onUploaded(created)
    } catch (err) {
      setError(errorKey(err))
    } finally {
      setBusy(false)
    }
  }

  return <section className="panel upload-panel" aria-labelledby="upload-title">
    <h2 id="upload-title">{t("uploadTitle")}</h2>
    <form className="upload-form" onSubmit={event => void submit(event)}>
      <label className="upload-field">{t("uploadChoose")}
        <input ref={inputRef} type="file" multiple
          accept=".png,.jpg,.jpeg,.mp4,.webm,image/png,image/jpeg,video/mp4,video/webm"
          disabled={busy} />
      </label>
      <button type="submit" disabled={busy}>{t(busy ? "uploading" : "uploadSubmit")}</button>
    </form>
    {error && <p className="notice" role="alert">{t(error)}</p>}
    {status && <p className="muted" role="status">{status}</p>}
  </section>
}
