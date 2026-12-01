import Icon from './Icon'

const STATUS = {
  queued: ['Queued', 'neutral'],
  running: ['Running', 'info'],
  needs_you: ['Needs you', 'warn'],
  done: ['Done', 'good'],
  stopped: ['Stopped', 'bad'],
  failed: ['Failed', 'bad'],
}

export function StatusBadge({ status }) {
  const [label, tone] = STATUS[status] ?? [status, 'neutral']
  return <span className={'badge badge-' + tone} data-status={status}>{label}</span>
}

export function PageHeader({ title, children, actions }) {
  return (
    <header className="page-head">
      <div className="page-heading">
        <h1>{title}</h1>
        {children}
      </div>
      {actions}
    </header>
  )
}

export function Alert({ tone = 'bad', children }) {
  if (!children) return null
  return (
    <div className={'alert alert-' + tone} role={tone === 'bad' ? 'alert' : 'status'}>
      <Icon name={tone === 'good' ? 'circleCheck' : 'warning'} size={18} />
      <div>{children}</div>
    </div>
  )
}

export function Empty({ icon = 'folder', title, children }) {
  return (
    <div className="empty">
      <span className="empty-icon"><Icon name={icon} size={22} /></span>
      <h2>{title}</h2>
      {children && <div className="muted">{children}</div>}
    </div>
  )
}

export function Loading({ children = 'Loading…' }) {
  return <p className="loading" role="status"><span className="spinner" />{children}</p>
}

export function LoadError({ error, onRetry }) {
  return (
    <div className="stack">
      <Alert>{error.message}</Alert>
      <div><button type="button" className="btn" onClick={onRetry}>Try again</button></div>
    </div>
  )
}

export function SearchField({ label, placeholder, value, onChange }) {
  return (
    <label className="search-field">
      <span className="sr-only">{label}</span>
      <Icon name="search" size={19} />
      <input type="search" value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} />
    </label>
  )
}

export function TableScroll({ label, children }) {
  return <div className="table-scroll" role="region" aria-label={label} tabIndex={0}>{children}</div>
}
