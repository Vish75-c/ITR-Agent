import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../../api'
import Icon from '../../components/Icon'
import { Alert, Empty, LoadError, Loading, PageHeader, SearchField, StatusBadge, TableScroll } from '../../components/ui'
import { customerName, when } from '../../format'
import { usePoll } from '../../hooks'
import { matchesRun } from './RunsPage'
import { KIND_LABEL } from './stages'

const shortFile = (path) => path ? path.split('/').slice(-2).join('/') : '—'

function EventsTable({ events, account = false }) {
  return (
    <TableScroll label={account ? 'Account activity' : 'Events for this fetch'}>
      <table className={'table event-table' + (account ? '' : ' sub-audit')} id={account ? 'other-activity-table' : undefined}>
        <thead>
          <tr>
            <th scope="col">When</th><th scope="col">Who</th><th scope="col">Action</th>{account && <th scope="col">PAN</th>}
            <th scope="col">File</th><th scope="col">SHA-256</th>
          </tr>
        </thead>
        <tbody>
          {events.map((event) => (
            <tr key={event.id}>
              <td className="nowrap">{when(event.at)}</td>
              <td>{event.actor_label}</td>
              <td><span className={'audit-action action-' + event.action}>{event.action.replaceAll('_', ' ')}</span></td>
              {account && <td className="mono">{event.pan || '—'}</td>}
              <td className="small" title={event.file_path}>{shortFile(event.file_path)}</td>
              <td className="mono small" title={event.sha256}>{event.sha256 ? event.sha256.slice(0, 12) : '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableScroll>
  )
}

function RunAudit({ runId }) {
  const { data: events, error, refresh } = usePoll(() => api.audit({ run: runId }), { interval: 4000, deps: [runId] })
  if (!events) {
    return <div className="audit-inset">{error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Loading events…</Loading>}</div>
  }
  return (
    <div className="audit-inset">
      <Alert>{error?.message}</Alert>
      {events.length ? <EventsTable events={events} /> : <p className="muted">No audit entries recorded for this fetch yet.</p>}
    </div>
  )
}

function RunRow({ run }) {
  const [open, setOpen] = useState(false)
  const detailId = 'run-audit-' + run.id
  const toggle = () => setOpen((value) => !value)

  return (
    <>
      <tr className="audit-run" onClick={toggle}>
        <td>
          <div className="audit-run-id">
            <button type="button" className="icon-btn audit-disclosure" aria-expanded={open} aria-controls={open ? detailId : undefined}
                    aria-label={(open ? 'Hide' : 'Show') + ' events for run #' + run.id}
                    onClick={(event) => { event.stopPropagation(); toggle() }}>
              <Icon name={open ? 'chevronDown' : 'chevron'} size={17} />
            </button>
            <Link to={'/runs/' + run.id} className="strong nowrap" onClick={(event) => event.stopPropagation()}>#{run.id}</Link>
          </div>
        </td>
        <td className="cell-lines"><strong>{customerName({ name: run.customer_name })}</strong><span className="mono muted">{run.pan}</span></td>
        <td>{KIND_LABEL[run.kind] ?? run.kind}</td>
        <td><StatusBadge status={run.status} /></td>
        <td className="nowrap">{when(run.created_at)}</td>
      </tr>
      {open && <tr className="audit-sub" id={detailId}><td colSpan={5}><RunAudit runId={run.id} /></td></tr>}
    </>
  )
}

function OtherActivity() {
  const { data: events, error, refresh } = usePoll(() => api.audit(), { interval: 5000 })
  if (!events) return <div className="panel">{error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Loading account activity…</Loading>}</div>
  const rows = events.filter((event) => !event.run)
  return (
    <>
      <Alert>{error?.message}</Alert>
      {rows.length ? <EventsTable events={rows} account /> : <Empty icon="history" title="No account activity recorded" />}
    </>
  )
}

export default function AuditPage() {
  const { data: runs, error, refresh } = usePoll(api.runs, { interval: 4000 })
  const [query, setQuery] = useState('')
  const [showOther, setShowOther] = useState(false)
  const visible = runs?.filter((run) => matchesRun(run, query))

  return (
    <>
      <PageHeader title="Audit log"><p>Review fetch events, file access, and changes to customer accounts.</p></PageHeader>
      {runs ? (
        <>
          <Alert>{error?.message}</Alert>
          <section className="card">
            <div className="panel-heading">
              <div><h2>Fetch activity</h2><p className="muted">Expand a run to see its recorded events and file hashes.</p></div>
              {runs.length > 0 && <SearchField label="Search fetch activity" placeholder="Search name, PAN or run #" value={query} onChange={setQuery} />}
            </div>
            {visible.length ? (
              <TableScroll label="Fetch audit activity">
                <table className="table audit-table" id="audit-table">
                  <thead><tr><th scope="col">Fetch</th><th scope="col">Customer</th><th scope="col">Document</th><th scope="col">Status</th><th scope="col">Requested</th></tr></thead>
                  <tbody>{visible.map((run) => <RunRow key={run.id} run={run} />)}</tbody>
                </table>
              </TableScroll>
            ) : (
              <Empty icon={runs.length ? 'search' : 'history'} title={runs.length ? 'No matching fetches' : 'No fetches recorded'}>
                {runs.length > 0 && <button type="button" className="btn btn-sm" onClick={() => setQuery('')}>Clear search</button>}
              </Empty>
            )}
          </section>
        </>
      ) : error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Loading audit history…</Loading>}

      <section className="card" aria-labelledby="account-audit-heading">
        <div className="panel-heading">
          <div><h2 id="account-audit-heading">Account activity</h2><p className="muted">Customer changes, consent records, and files opened by staff.</p></div>
          <button type="button" className="btn btn-sm" aria-expanded={showOther} aria-controls="account-audit"
                  onClick={() => setShowOther((value) => !value)}>
            {showOther ? 'Hide' : 'Show'} other account activity <Icon name={showOther ? 'chevronDown' : 'chevron'} size={16} />
          </button>
        </div>
        <div id="account-audit" hidden={!showOther}>{showOther && <OtherActivity />}</div>
      </section>
    </>
  )
}
