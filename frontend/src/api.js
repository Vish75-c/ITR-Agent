// Fetch wrapper for the Django API. Sends the CSRF token Django sets in the csrftoken cookie.

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.error ?? body?.detail ?? firstFieldError(body) ?? `Request failed (${status})`)
    this.status = status
    this.code = body?.code
    this.body = body ?? {}
  }
}

function firstFieldError(body) {
  if (!body || typeof body !== 'object') return null
  const [field, msgs] = Object.entries(body)[0] ?? []
  return field && Array.isArray(msgs) ? `${field}: ${msgs[0]}` : null
}

function csrfToken() {
  return document.cookie.split('; ').find((c) => c.startsWith('csrftoken='))?.split('=')[1] ?? ''
}

async function request(method, path, body) {
  const res = await fetch(`/api${path}`, {
    method,
    credentials: 'same-origin',
    headers: {
      ...(body ? { 'Content-Type': 'application/json' } : {}),
      ...(method !== 'GET' ? { 'X-CSRFToken': csrfToken() } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  })
  if (res.status === 204) return null
  const data = await res.json().catch(() => null)
  if (!res.ok) {
    if (res.status === 403 || res.status === 401) window.dispatchEvent(new Event('itr:signed-out'))
    throw new ApiError(res.status, data)
  }
  return data
}

const qs = (params) => {
  const p = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== '' && v !== null))
  return p.toString() ? `?${p}` : ''
}

export const api = {
  session: () => request('GET', '/auth/session/'),
  login: (username, password) => request('POST', '/auth/login/', { username, password }),
  logout: () => request('POST', '/auth/logout/'),

  customers: () => request('GET', '/tax-fetch/customers/'),
  customer: (id) => request('GET', `/tax-fetch/customers/${id}/`),
  addCustomer: (body) => request('POST', '/tax-fetch/customers/', body),
  updatePassword: (id, password) => request('POST', `/tax-fetch/customers/${id}/password/`, { password }),
  changePortal: (id, portal_url) => request('POST', `/tax-fetch/customers/${id}/portal/`, { portal_url }),
  portals: () => request('GET', '/tax-fetch/customers/portals/'),
  withdrawConsent: (id) => request('POST', `/tax-fetch/customers/${id}/withdraw-consent/`),
  deleteCustomer: (id) => request('DELETE', `/tax-fetch/customers/${id}/`),

  runs: (params = {}) => request('GET', `/tax-fetch/runs/${qs(params)}`),
  run: (id) => request('GET', `/tax-fetch/runs/${id}/`),
  startRun: (body) => request('POST', '/tax-fetch/runs/', body),

  needsYou: () => request('GET', '/tax-fetch/needs-you/'),
  answer: (id, answer) => request('POST', `/tax-fetch/needs-you/${id}/answer/`, { answer }),

  files: (params) => request('GET', `/tax-fetch/files/${qs(params)}`),
  fileContent: (id) => request('GET', `/tax-fetch/files/${id}/content/`),
  filedReturns: (customer) => request('GET', `/tax-fetch/filed-returns/${qs({ customer })}`),
  audit: (params = {}) => request('GET', `/tax-fetch/audit/${qs(params)}`),
}
