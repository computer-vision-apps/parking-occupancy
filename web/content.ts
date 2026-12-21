import bundled from "../public/parking-occupancy.model.json"

export type Key = keyof typeof bundled.locales["en-US"]
type Dictionary = Record<Key, string>
const original: Dictionary = bundled.locales["en-US"]
let messages = original
let locale = bundled.defaultLocale
const pattern = /\{([a-zA-Z]+)\}/g

function placeholders(value: string) {
  return Array.from(value.matchAll(pattern), match => match[1]).sort().join(",")
}

function isDictionary(value: unknown): value is Dictionary {
  if (!value || typeof value !== "object") return false
  const entries = value as Record<string, unknown>
  const keys = Object.keys(original) as Key[]
  return Object.keys(entries).length === keys.length && keys.every(key => {
    const translated = entries[key]
    return typeof translated === "string" && translated.length > 0 &&
      translated.length <= 512 && placeholders(translated) === placeholders(original[key])
  })
}

export async function loadContent() {
  try {
    const response = await fetch("/parking-occupancy.model.json", { signal: AbortSignal.timeout(1800) })
    if (!response.ok) return
    const model = await response.json()
    const available = model?.locales
    if (model?.schemaVersion !== 1 || model.defaultLocale !== bundled.defaultLocale ||
        !available || !isDictionary(available[model.defaultLocale]) ||
        !Object.values(available).every(isDictionary)) return

    const preferred = navigator.languages.find(language => Object.hasOwn(available, language))
    locale = preferred ?? model.defaultLocale
    messages = available[locale] as Dictionary
  } catch {
    // The bundled default comes from the same versioned content model.
    messages = original
  }
  document.documentElement.lang = locale
  document.documentElement.dir = /^(ar|fa|he|ur)(-|$)/.test(locale) ? "rtl" : "ltr"
}

export function t(key: Key, args: Record<string, string | number> = {}): string {
  return (messages[key] ?? original[key] ?? original.genericError).replace(pattern, (match, name: string) =>
    Object.hasOwn(args, name) ? String(args[name]) : match
  )
}

export function formattedTime(time: string) {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "medium" }).format(new Date(time))
}

export function seconds(value: number) {
  return t("seconds", { value: new Intl.NumberFormat(locale, { maximumFractionDigits: 3 }).format(value) })
}

export function minutes(value: number) {
  return new Intl.NumberFormat(locale, { style: "unit", unit: "minute", unitDisplay: "long" }).format(value)
}

export function percent(value: number) {
  return new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 }).format(value)
}
