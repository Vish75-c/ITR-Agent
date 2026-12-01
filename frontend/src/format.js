const inr = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 })
export const rupees = (value) => value == null ? '—' : inr.format(value)

const dateParts = { day: '2-digit', month: 'short', year: 'numeric' }
const timestamp = new Intl.DateTimeFormat('en-IN', { ...dateParts, hour: '2-digit', minute: '2-digit' })
const calendarDate = new Intl.DateTimeFormat('en-IN', dateParts)
const utcDate = new Intl.DateTimeFormat('en-IN', { ...dateParts, timeZone: 'UTC' })
const clock = new Intl.DateTimeFormat('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })

function formatDate(format, value) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : format.format(date)
}

export const when = (iso) => formatDate(timestamp, iso)
export const day = (iso) => formatDate(/^\d{4}-\d{2}-\d{2}$/.test(iso) ? utcDate : calendarDate, iso)
export const time = (iso) => formatDate(clock, iso)

export function ago(iso) {
  if (!iso) return '—'
  const seconds = Math.round((Date.now() - new Date(iso).getTime()) / 1000)
  if (seconds < 60) return 'Just now'
  if (seconds < 3600) return Math.floor(seconds / 60) + ' min ago'
  if (seconds < 86400) return Math.floor(seconds / 3600) + ' h ago'
  return day(iso)
}

export const secs = (value) => value == null ? '' : (value < 10 ? value.toFixed(1) : Math.round(value)) + ' s'
export const customerName = (customer) => customer?.name || 'Name pending'

export function host(url) {
  if (!url) return '—'
  try { return new URL(url).host } catch { return url }
}

export function bytes(size) {
  if (size == null) return '—'
  if (size < 1024) return size + ' B'
  if (size < 1024 ** 2) return (size / 1024).toFixed(1) + ' KB'
  return (size / 1024 ** 2).toFixed(1) + ' MB'
}
