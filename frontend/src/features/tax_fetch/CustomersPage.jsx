import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../../api'
import Icon from '../../components/Icon'
import { Alert, Empty, LoadError, Loading, PageHeader, SearchField } from '../../components/ui'
import { ago, customerName, when } from '../../format'
import { usePoll } from '../../hooks'
import { customerInitials, customerStatus, CustomerState, PortalLink } from './CustomerIdentity'
import FetchButtons from './FetchButtons'

function CustomerMetrics({ customers }) {
  const inProgress = customers.filter((customer) => customer.active_run).length
  const needsAttention = customers.filter((customer) => customer.login_blocked || !customer.has_consent).length
  const metrics = [
    ['users', 'Total customers', customers.length, 'neutral'],
    ['activity', 'Runs in progress', inProgress, 'info'],
    ['warning', 'Needs attention', needsAttention, 'warn'],
  ]

  return (
    <dl className="metrics">
      {metrics.map(([icon, label, count, tone]) => (
        <div className="card metric" key={label}>
          <dt><span className={'metric-icon metric-' + tone}><Icon name={icon} size={21} /></span><span>{label}</span></dt>
          <dd>{count}</dd>
        </div>
      ))}
    </dl>
  )
}

function CustomerDirectory({ customers, onFetchError }) {
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('')
  const search = query.trim().toLowerCase()
  const visible = customers.filter((customer) =>
    (!status || customerStatus(customer) === status) &&
    [customer.name, customer.pan, customer.portal_url].some((value) => (value ?? '').toLowerCase().includes(search)),
  )
  const filtered = !!(search || status)

  return (
    <section className="card directory" aria-labelledby="directory-heading">
      <div className="panel-heading directory-heading">
        <div>
          <h2 id="directory-heading">Customer directory</h2>
          <p className="muted">{filtered ? visible.length + ' of ' : ''}{customers.length} {customers.length === 1 ? 'customer' : 'customers'}</p>
        </div>
        {customers.length > 0 && (
          <div className="filter-row">
            <SearchField label="Search customers" placeholder="Search name, PAN or portal" value={query} onChange={setQuery} />
            <select aria-label="Filter by customer status" value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">All statuses</option>
              <option value="ready">Ready</option>
              <option value="running">In progress</option>
              <option value="blocked">Login blocked</option>
              <option value="no-consent">No consent</option>
            </select>
          </div>
        )}
      </div>

      {visible.length > 0 ? (
        <div className="directory-table">
          <table className="table customer-table" id="customers-table" aria-labelledby="directory-heading" role="table">
            <thead role="rowgroup">
              <tr role="row">
                <th scope="col" role="columnheader">Customer</th>
                <th scope="col" role="columnheader">Portal website</th>
                <th scope="col" role="columnheader">Last fetched</th>
                <th scope="col" role="columnheader">Status</th>
                <th scope="col" role="columnheader" className="align-right">Actions</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {visible.map((customer) => (
                <tr key={customer.id} data-pan={customer.pan} data-portal={customer.portal_url} role="row">
                  <td role="cell" className="customer-cell">
                    <div className="customer-person">
                      <span className="avatar customer-avatar" aria-hidden="true">{customerInitials(customer.name, customer.pan)}</span>
                      <div className="cell-lines">
                        <Link to={'/customers/' + customer.id} className="strong">{customerName(customer)}</Link>
                        <span className="mono muted">{customer.pan}</span>
                      </div>
                    </div>
                  </td>
                  <td role="cell" className="customer-portal">
                    <span className="mobile-cell-label">Portal website</span><PortalLink customer={customer} />
                  </td>
                  <td role="cell" className="customer-fetched">
                    <span className="mobile-cell-label">Last fetched</span>
                    <span title={customer.last_fetched_at ? when(customer.last_fetched_at) : undefined}>
                      {customer.last_fetched_at ? ago(customer.last_fetched_at) : 'Not fetched yet'}
                    </span>
                  </td>
                  <td role="cell" className="customer-state"><CustomerState customer={customer} /></td>
                  <td role="cell" className="customer-actions"><FetchButtons customer={customer} compact onError={onFetchError} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty icon={filtered ? 'search' : 'users'} title={filtered ? 'No matching customers' : 'No customers yet'}>
          {filtered ? (
            <button type="button" className="btn btn-sm" onClick={() => { setQuery(''); setStatus('') }}>Clear filters</button>
          ) : 'Add your first customer to collect AIS and filed returns.'}
        </Empty>
      )}
    </section>
  )
}

export default function CustomersPage() {
  const { data: customers, error, refresh } = usePoll(api.customers, { interval: 4000 })
  const [adding, setAdding] = useState(false)
  const [message, setMessage] = useState(null)

  return (
    <>
      <PageHeader title="Tax customers" actions={
        <button type="button" className="btn btn-primary" id="add-customer" onClick={() => setAdding(true)}>
          <Icon name="plus" size={19} /> Add customer
        </button>
      }>
        <p>Manage customer accounts and collect their tax documents.</p>
      </PageHeader>
      {adding && <AddCustomerDialog onClose={() => setAdding(false)} onAdded={refresh} />}
      <Alert>{message}</Alert>
      {customers ? (
        <>
          <Alert>{error?.message}</Alert>
          <CustomerMetrics customers={customers} />
          <CustomerDirectory customers={customers} onFetchError={setMessage} />
        </>
      ) : error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Loading customers…</Loading>}
    </>
  )
}

function AddCustomerDialog({ onClose, onAdded }) {
  const navigate = useNavigate()
  const dialog = useRef(null)
  const { data: portals, error: portalsError, refresh } = usePoll(api.portals, { active: false })
  const [form, setForm] = useState({ portal_url: null, pan: '', password: '', consent_note: '', consent: false })
  const [created, setCreated] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const portalUrl = form.portal_url ?? portals?.default ?? ''
  const update = (field, value) => setForm((previous) => ({ ...previous, [field]: value }))

  useEffect(() => {
    const node = dialog.current
    node.showModal()
    return () => node.close()
  }, [])

  async function submit(event) {
    event.preventDefault()
    if (busy || !portals) return
    const kind = event.nativeEvent.submitter?.value
    setError(null)
    setBusy(true)
    let customer = created

    try {
      if (!customer) {
        customer = await api.addCustomer({
          portal_url: portalUrl, pan: form.pan, password: form.password,
          ...(portals.require_consent ? { consent_note: form.consent_note } : {}),
        })
        setCreated(customer)
        update('password', '')
        onAdded()
      }
      if (kind) {
        const run = await api.startRun({ customer: customer.id, kind, ...(kind === 'ais' ? { fy: null } : { years: 0 }) })
        navigate('/runs/' + run.id)
      } else {
        onClose()
      }
    } catch (err) {
      setError(customer ? 'Customer added. The fetch could not start. ' + err.message : err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <dialog className="dialog" ref={dialog} aria-labelledby="add-customer-title" onCancel={(event) => {
      event.preventDefault()
      if (!busy) onClose()
    }}>
      <form id="add-customer-form" onSubmit={submit}>
        <div className="dialog-header">
          <span className="feature-icon"><Icon name="userPlus" size={23} /></span>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close add customer" disabled={busy}>
            <Icon name="close" size={20} />
          </button>
          <h2 id="add-customer-title">Add customer</h2>
          <p className="muted">The customer’s name is filled in after the first successful portal login.</p>
        </div>

        <div className="dialog-body">
          <Alert>{error}</Alert>
          {created ? (
            <p className="muted">Choose a fetch to retry or <Link to={'/customers/' + created.id}>open the customer’s account</Link>.</p>
          ) : !portals ? (
            portalsError ? <LoadError error={portalsError} onRetry={refresh} /> : <Loading>Loading portal settings…</Loading>
          ) : (
            <fieldset className="customer-form" disabled={busy}>
              <label className="field form-span">
                Portal website
                <input name="portal_url" type="url" value={portalUrl} onChange={(e) => update('portal_url', e.target.value)}
                       list="known-portals" maxLength={300} required placeholder="https://portal.example.com" />
                <datalist id="known-portals">{portals.portals.map((url) => <option key={url} value={url} />)}</datalist>
                <span className="hint">This website receives the portal credentials entered below.</span>
              </label>
              <label className="field">
                PAN
                <input name="pan" value={form.pan} onChange={(e) => update('pan', e.target.value.toUpperCase())}
                       pattern="[A-Z]{5}[0-9]{4}[A-Z]" maxLength={10} required placeholder="ABCDE1234F"
                       autoCapitalize="characters" spellCheck={false} autoComplete="off" title="Enter a valid 10-character PAN" />
              </label>
              <label className="field">
                Portal password
                <input name="password" type="password" value={form.password} onChange={(e) => update('password', e.target.value)}
                       required autoComplete="new-password" />
              </label>
              {portals.require_consent && (
                <>
                  <label className="field form-span">
                    How consent was given
                    <input name="consent_note" value={form.consent_note} onChange={(e) => update('consent_note', e.target.value)}
                           maxLength={300} required placeholder="For example, signed consent form" />
                  </label>
                  <label className="check form-span">
                    <input type="checkbox" name="consent" checked={form.consent} onChange={(e) => update('consent', e.target.checked)} required />
                    The taxpayer agreed to this collection of their AIS and filed returns.
                  </label>
                </>
              )}
            </fieldset>
          )}
        </div>

        <div className="dialog-footer">
          {!created && <button type="submit" className="btn btn-sm" disabled={busy || !portals}>Add only</button>}
          <button type="submit" value="ais" className="btn btn-sm btn-primary" id="add-and-fetch-ais" disabled={busy || !portals}>
            {created ? 'Retry fetch AIS' : 'Add & fetch AIS'}
          </button>
          <button type="submit" value="filed_returns" className="btn btn-sm" id="add-and-fetch-returns" disabled={busy || !portals}>
            {created ? 'Retry filed returns' : 'Add & fetch filed returns'}
          </button>
          {busy && <span className="muted small" role="status">{created ? 'Starting the fetch…' : 'Saving customer…'}</span>}
        </div>
      </form>
    </dialog>
  )
}
