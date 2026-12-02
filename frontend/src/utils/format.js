// Small formatting helpers shared by the sidebar, the collections overview
// and the admin console. Kept dependency-free so they can be unit-tested.

/** 5368709120 → "5 GB", 1288490189 → "1.2 GB", 12288 → "12 KB". Mirrors
 *  services/storage_quota.format_bytes so the UI and API error text agree. */
export function formatBytes(n) {
  const value = Number(n) || 0
  const units = [
    ['TB', 1024 ** 4],
    ['GB', 1024 ** 3],
    ['MB', 1024 ** 2],
    ['KB', 1024],
  ]
  for (const [unit, size] of units) {
    if (value >= size) {
      const v = value / size
      return `${v >= 10 || Number.isInteger(v) ? v.toFixed(0) : v.toFixed(1)} ${unit}`
    }
  }
  return `${value} B`
}

/** "used of limit" with the percentage, for titles and aria labels. */
export function describeStorage(used, limit) {
  if (!limit) return `${formatBytes(used)} used`
  const pct = Math.min(100, Math.round((used / limit) * 100))
  return `${formatBytes(used)} of ${formatBytes(limit)} used (${pct}%)`
}

/** 1 → "1 source", 2 → "2 sources", 1200 → "1,200 sources". The plural is
 *  the noun plus "s" unless given. One place, so no screen says "1 sources"
 *  or "source(s)". */
export function countOf(n, one, many = `${one}s`) {
  const value = Number(n) || 0
  return `${value.toLocaleString()} ${value === 1 ? one : many}`
}

// Dates. One way to write a day and one way to write a moment, in the
// reader's own locale and time zone, so the audit trail, the token list and
// a saved report agree. Anything that is not a date prints as an em dash.
const toDate = (value) => {
  if (value == null || value === '') return null
  // Seconds since the epoch (the server's token and job timestamps) or
  // milliseconds (what the browser keeps); a string goes to Date as it is.
  const date = value instanceof Date ? value
    : new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value)
  return Number.isNaN(date.getTime()) ? null : date
}

/** "Dec 2, 2026" */
export function formatDate(value, fallback = '—') {
  const date = toDate(value)
  return date ? date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' }) : fallback
}

/** "Dec 2, 2026, 2:15 PM" */
export function formatDateTime(value, fallback = '—') {
  const date = toDate(value)
  return date
    ? date.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
    : fallback
}

/** "just now", "5 minutes ago", "1 hour ago", "3 days ago", then the date. */
export function formatAgo(value, { now = Date.now(), fallback = '—' } = {}) {
  const date = toDate(value)
  if (!date) return fallback
  const seconds = Math.max(0, Math.round((now - date.getTime()) / 1000))
  if (seconds < 60) return 'just now'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${countOf(minutes, 'minute')} ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${countOf(hours, 'hour')} ago`
  const days = Math.floor(hours / 24)
  if (days < 30) return `${countOf(days, 'day')} ago`
  return formatDate(date)
}
