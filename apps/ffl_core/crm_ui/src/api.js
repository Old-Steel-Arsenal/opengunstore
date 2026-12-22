// Calls to the server, and the page's shared state.
import { reactive } from 'vue'
import { toast } from 'frappe-ui'

export const boot = window.crmBoot
export const me = boot.user
export const prefs = reactive({ ...boot.prefs })
export const counts = reactive({ inbox: 0, mine: 0, sell: 0, other: 0 })

const plain = (html) => new DOMParser().parseFromString(String(html), 'text/html').body.textContent.trim()

function reasonOf(data, status) {
  try {
    const messages = JSON.parse(data._server_messages || '[]').map((m) => { const p = JSON.parse(m); return plain(p.message ?? p) })
    if (messages.length) return messages.at(-1)
  } catch { /* not a list of messages */ }
  if (status === 403) return 'You do not have access to this.'
  if (status === 404) return 'This no longer exists.'
  return 'Something went wrong. Try again.'
}

async function request(method, options) {
  let res
  try {
    res = await fetch('/api/method/' + method, { method: 'POST', ...options, headers: { Accept: 'application/json', 'X-Frappe-CSRF-Token': boot.csrf_token, ...options.headers } })
  } catch {
    throw new Error('No connection. Try again.')
  }
  const data = await res.json().catch(() => ({}))
  if (res.ok) return data.message
  if (res.status === 401 || data.session_expired) {
    window.location.href = '/login?redirect-to=' + encodeURIComponent(window.location.pathname)
  }
  // Signing in on another tab changed the session's token: the page gets the new one (what is being written is kept).
  if (data.exc_type === 'CSRFTokenError' && Date.now() - (sessionStorage.crmReloaded || 0) > 30000) {
    sessionStorage.crmReloaded = Date.now()
    window.location.reload()
  }
  throw Object.assign(new Error(reasonOf(data, res.status)), { status: res.status, type: data.exc_type })
}

export const call = (method, args = {}) => request(method, { body: JSON.stringify(args), headers: { 'Content-Type': 'application/json' } })
export const app = (name, args) => call('ffl_core.api.crm_app.' + name, args)
export const crm = (name, args) => call('ffl_core.api.crm.' + name, args)

export function upload(file, { doctype, name, isPrivate = true } = {}) {
  const body = new FormData()
  body.append('file', file, file.name)
  body.append('is_private', isPrivate ? '1' : '0')
  body.append('folder', 'Home/Attachments')
  if (doctype) { body.append('doctype', doctype); body.append('docname', name) }
  return request('upload_file', { body })
}

export const fail = (e) => toast.error(e.message)

/** Runs an action, shows why it failed. True when it worked. */
export async function attempt(action, done) {
  try {
    await action()
  } catch (e) {
    fail(e)
    return false
  }
  if (done) toast.success(done)
  return true
}

export const refreshCounts = () => app('counts').then((c) => Object.assign(counts, c)).catch(() => {})   // the next minute asks again

export function savePrefs(values) {
  const before = { ...prefs }
  Object.assign(prefs, values)
  return attempt(() => app('save_prefs', { values })).then((ok) => { if (!ok) Object.assign(prefs, before); return ok })
}

/** Back to the old CRM in one click, on the same record; links open there from now on. */
export async function openOldCrm(route) {
  const kind = { conversation: 'deals', mail: 'leads' }[route.name]
  await app('save_prefs', { values: { version: 'old' } }).catch(() => {})   // the old CRM opens whatever happens here
  window.location.href = kind ? `/crm/${kind}/${encodeURIComponent(route.params.name)}#emails` : '/crm'
}
