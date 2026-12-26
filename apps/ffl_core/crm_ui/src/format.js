import { boot } from './api.js'

const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate())

export function timeLabel(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  const time = d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
  const days = Math.round((day(new Date()) - day(d)) / 86400000)
  if (days === 0) return time
  if (days === 1) return 'Yesterday ' + time
  return dateLabel(iso) + ' ' + time
}
export function dateLabel(iso) {
  const d = new Date(/^\d{4}-\d\d-\d\d$/.test(iso) ? iso + 'T00:00' : iso)
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: d.getFullYear() === new Date().getFullYear() ? undefined : 'numeric' })
}
export function waitingLabel(iso) {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000))
  if (minutes < 60) return minutes + 'm'
  if (minutes < 60 * 24) return Math.floor(minutes / 60) + 'h'
  return Math.floor(minutes / 1440) + 'd'
}
export const waitingLong = (iso) => Date.now() - new Date(iso) > 3600000

export const count = (n, one, many) => `${n} ${n === 1 ? one : many}`
export const money = (n) => Number(n || 0).toLocaleString('en-US', { style: 'currency', currency: boot.currency || 'USD' })
export const fileSize = (b) => (!b ? '' : b >= 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB')
export const isImage = (name) => /\.(jpe?g|png|gif|webp)$/i.test(name || '')

/** The time as the server keeps it: the store's own, without a zone. */
export const storeTime = (iso) => new Date(iso).toLocaleString('sv-SE', { timeZone: boot.timezone })

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c])
export const escapeHtml = esc
export const textToHtml = (t) => t.split(/\n{2,}/).map((p) => `<p>${esc(p).replace(/\n/g, '<br>')}</p>`).join('')
export const reSubject = (s) => (/^re:/i.test(s) ? s : 'Re: ' + s)

/** The addresses in a header line such as `"Doe, Pat" <pat@example.com>, sam@example.com`. */
export const addresses = (line) => [...new Set((line || '').match(/[^\s<>,;"']+@[^\s<>,;"']+/g) || [])]
