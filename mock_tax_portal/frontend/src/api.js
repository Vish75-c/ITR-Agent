// Small fetch wrapper for the TaxDesk API.
// 429 and expired-session responses are broadcast as window events so the
// app can route to the right screen from one place (see App.jsx).

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.error ?? `Request failed (${status})`)
    this.status = status
    this.code = body?.code
    this.body = body ?? {}
  }
}

async function request(method, path, body) {
  const res = await fetch(`/api${path}`, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    if (res.status === 429) window.dispatchEvent(new CustomEvent('taxdesk:rate-limited', { detail: data }))
    if (data.code === 'session_expired') window.dispatchEvent(new CustomEvent('taxdesk:session-expired'))
    throw new ApiError(res.status, data)
  }
  return data
}

export const api = {
  authState: () => request('GET', '/auth/state'),
  submitPan: (pan) => request('POST', '/auth/pan', { pan }),
  submitPassword: (password, secureMessageConfirmed) =>
    request('POST', '/auth/password', { password, secure_message_confirmed: secureMessageConfirmed }),
  submitOtp: (otp) => request('POST', '/auth/otp', { otp }),
  logout: () => request('POST', '/auth/logout'),
  dashboard: () => request('GET', '/dashboard'),
  me: () => request('GET', '/me'),
  dismissNotice: () => request('POST', '/notice/dismiss'),
  aisIndex: () => request('GET', '/ais'),
  aisDetail: (fy) => request('GET', `/ais/${encodeURIComponent(fy)}`),
  aisCaptcha: (fy, format) => request('POST', `/ais/${encodeURIComponent(fy)}/captcha`, { format }),
  aisDownload: (fy, format, captchaId, captchaAnswer) =>
    request('POST', `/ais/${encodeURIComponent(fy)}/download`,
      { format, captcha_id: captchaId, captcha_answer: captchaAnswer }),
  filedReturns: () => request('GET', '/filed-returns'),
  returnCaptcha: (ack, doc) => request('POST', `/filed-returns/${encodeURIComponent(ack)}/captcha`, { doc }),
  returnDownload: (ack, doc, captchaId, captchaAnswer) =>
    request('POST', `/filed-returns/${encodeURIComponent(ack)}/download`,
      { doc, captcha_id: captchaId, captcha_answer: captchaAnswer }),
}

// Start a real browser download (Content-Disposition: attachment) for a one-time link.
export function startDownload(url, filename) {
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
}
