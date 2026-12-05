// Mirrors STAGE_FOR_STEP in backend/payroll/features/tax_fetch/worker.py.
export const STAGES = [
  { id: 'queued', label: 'Queued' },
  { id: 'logging_in', label: 'Logging in' },
  { id: 'opening', label: 'Opening' },
  { id: 'captcha', label: 'CAPTCHA' },
  { id: 'downloading', label: 'Downloading' },
  { id: 'checking', label: 'Checking' },
  { id: 'done', label: 'Done' },
]

const STAGE_FOR_STEP = {
  start: 'logging_in', login: 'logging_in', otp: 'logging_in',
  open_ais: 'opening', open_returns: 'opening', llm: 'opening', select_fy: 'opening', read_returns: 'opening',
  activity_history: 'opening',
  captcha: 'captcha', download: 'downloading', check: 'checking', saved: 'checking', done: 'checking',
}

// Seconds spent in each stage, from the step timestamps (stages repeat for filed returns).
export function stageTimes(run) {
  const times = Object.fromEntries(STAGES.map((s) => [s.id, 0]))
  if (run.started_at) times.queued = (new Date(run.started_at) - new Date(run.created_at)) / 1000
  const events = run.steps.map((s) => ({ stage: STAGE_FOR_STEP[s.step] ?? null, t: new Date(s.created_at) }))
  const end = run.finished_at ? new Date(run.finished_at) : new Date()
  events.forEach((e, i) => {
    if (!e.stage) return
    const next = events[i + 1]?.t ?? end
    times[e.stage] += Math.max(0, (next - e.t) / 1000)
  })
  return times
}

export const KIND_LABEL = { ais: 'AIS', filed_returns: 'Filed returns', both: 'AIS + filed returns' }
export const ACTIVE = ['queued', 'running', 'needs_you']
