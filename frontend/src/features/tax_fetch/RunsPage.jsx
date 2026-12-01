import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../../api'
import { Alert, Empty, LoadError, Loading, PageHeader, SearchField, StatusBadge, TableScroll } from '../../components/ui'
import { customerName, secs, when } from '../../format'
import { usePoll } from '../../hooks'
import { KIND_LABEL, STAGES } from './stages'

export function RunsTable({ runs, showCustomer = true }) {
  if (!runs.length) return <Empty icon="activity" title="No runs yet">Fetch AIS or filed returns to start a run.</Empty>
  return (
    <TableScroll label="Fetch run history">
      <table className="table runs-table" id="runs-table">
        <thead>
          <tr>
            <th scope="col">Run</th>{showCustomer && <th scope="col">Customer</th>}<th scope="col">Document</th>
            <th scope="col">Status</th><th scope="col">Stage or error</th><th scope="col">Requested</th><th scope="col" className="num">Duration</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.id}>
              <td><Link to={'/runs/' + run.id} className="strong nowrap">#{run.id}</Link></td>
              {showCustomer && (
                <td className="cell-lines">
                  <Link to={'/customers/' + run.customer} className="strong">{customerName({ name: run.customer_name })}</Link>
                  <span className="mono muted">{run.pan}</span>
                </td>
              )}
              <td>{KIND_LABEL[run.kind] ?? run.kind}</td>
              <td><StatusBadge status={run.status} /></td>
              <td>{run.error_code ? <code>{run.error_code}</code> : STAGES.find((stage) => stage.id === run.stage)?.label ?? '—'}</td>
              <td className="nowrap">{when(run.created_at)}</td>
              <td className="num">{secs(run.seconds) || '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableScroll>
  )
}

export function matchesRun(run, query) {
  const term = query.trim().toLowerCase()
  return [run.customer_name, run.pan, String(run.id), '#' + run.id].some((value) => (value ?? '').toLowerCase().includes(term))
}

export default function RunsPage() {
  const { data: runs, error, refresh } = usePoll(api.runs, { interval: 2000 })
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('')
  const [kind, setKind] = useState('')
  const visible = runs?.filter((run) => matchesRun(run, query) && (!status || run.status === status) && (!kind || run.kind === kind))

  return (
    <>
      <PageHeader title="Runs"><p>Track active fetches and look up previous runs.</p></PageHeader>
      {runs ? (
        <>
          <Alert>{error?.message}</Alert>
          <section className="card">
            <div className="panel-heading">
              <div><h2>Fetch history</h2><p className="muted">{visible.length} of {runs.length} runs</p></div>
              {runs.length > 0 && (
                <div className="filter-row">
                  <SearchField label="Search runs" placeholder="Search name, PAN or run #" value={query} onChange={setQuery} />
                  <select aria-label="Filter by run status" value={status} onChange={(e) => setStatus(e.target.value)}>
                    <option value="">All statuses</option>
                    <option value="queued">Queued</option><option value="running">Running</option><option value="needs_you">Needs you</option>
                    <option value="done">Done</option><option value="stopped">Stopped</option><option value="failed">Failed</option>
                  </select>
                  <select aria-label="Filter by document type" value={kind} onChange={(e) => setKind(e.target.value)}>
                    <option value="">All documents</option>
                    {Object.entries(KIND_LABEL).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                </div>
              )}
            </div>
            {!visible.length && runs.length ? (
              <Empty icon="search" title="No matching runs">
                <button type="button" className="btn btn-sm" onClick={() => { setQuery(''); setStatus(''); setKind('') }}>Clear filters</button>
              </Empty>
            ) : <RunsTable runs={visible} />}
          </section>
        </>
      ) : error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Loading runs…</Loading>}
    </>
  )
}
