import { useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api } from '../../api'
import Icon from '../../components/Icon'
import { Alert, LoadError, Loading, PageHeader } from '../../components/ui'
import { customerName, when } from '../../format'
import { usePoll } from '../../hooks'
import AisView from './AisView'
import { CustomerState, PortalLink } from './CustomerIdentity'
import FetchButtons from './FetchButtons'
import FiledReturnsView from './FiledReturnsView'
import { RunsTable } from './RunsPage'

const tabs = [['ais', 'AIS'], ['returns', 'Filed returns'], ['runs', 'Runs'], ['settings', 'Account']]

export default function CustomerPage() {
  const { id } = useParams()
  const [params] = useSearchParams()
  const requestedTab = params.get('tab')
  const tab = tabs.some(([key]) => key === requestedTab) ? requestedTab : 'ais'
  const [message, setMessage] = useState(null)
  const { data: customer, error, refresh } = usePoll(() => api.customer(id), { interval: 4000, deps: [id] })

  return (
    <>
      <nav className="crumbs" aria-label="Breadcrumb">
        <Link to="/customers"><Icon name="back" size={16} /> Tax customers</Link>
      </nav>
      {customer ? (
        <>
          <PageHeader title={customerName(customer)} actions={<FetchButtons customer={customer} onError={setMessage} />}>
            <div className="customer-summary">
              <span className="mono">{customer.pan}</span>
              <PortalLink customer={customer} />
              <CustomerState customer={customer} />
            </div>
            {customer.last_fetched_at && <p className="small">Last fetched {when(customer.last_fetched_at)}</p>}
          </PageHeader>
          <Alert>{message || error?.message}</Alert>
          {customer.login_blocked && (
            <Alert tone="warn">
              Portal login blocked{customer.login_blocked_reason ? ' · ' + customer.login_blocked_reason : ''}.{' '}
              <Link to="?tab=settings">Update the portal password</Link> to enable new fetches.
            </Alert>
          )}

          <nav className="tabs" aria-label="Customer sections">
            {tabs.map(([key, label]) => (
              <Link key={key} to={'?tab=' + key} aria-current={tab === key ? 'page' : undefined}>{label}</Link>
            ))}
          </nav>

          {tab === 'ais' && <AisView customer={customer} />}
          {tab === 'returns' && <FiledReturnsView customer={customer} />}
          {tab === 'runs' && <CustomerRuns customer={customer} />}
          {tab === 'settings' && <AccountTab customer={customer} onChange={refresh} />}
        </>
      ) : error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Loading customer…</Loading>}
    </>
  )
}

function CustomerRuns({ customer }) {
  const { data, error, refresh } = usePoll(() => api.runs({ customer: customer.id }), { interval: 2000, deps: [customer.id] })
  if (!data) return error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Loading runs…</Loading>
  return <><Alert>{error?.message}</Alert><RunsTable runs={data} showCustomer={false} /></>
}

function AccountTab({ customer, onChange }) {
  const navigate = useNavigate()
  const [password, setPassword] = useState('')
  const [portalDraft, setPortalDraft] = useState(null)
  const [feedback, setFeedback] = useState(null)
  const [pending, setPending] = useState(null)
  const portal = portalDraft ?? customer.portal_url
  const name = customer.name || customer.pan

  async function save(action, request) {
    setFeedback(null)
    setPending(action)
    try {
      const message = await request()
      if (message) {
        setFeedback({ message, tone: 'good' })
        await onChange()
      }
    } catch (err) {
      setFeedback({ message: err.message, tone: 'bad' })
    } finally {
      setPending(null)
    }
  }

  function savePortal(event) {
    event.preventDefault()
    save('portal', async () => {
      const updated = await api.changePortal(customer.id, portal)
      setPortalDraft(updated.portal_url)
      return 'Portal website updated.'
    })
  }

  function savePassword(event) {
    event.preventDefault()
    save('password', async () => {
      await api.updatePassword(customer.id, password)
      setPassword('')
      return 'Portal password updated.'
    })
  }

  function withdraw() {
    if (!window.confirm('Withdraw consent for ' + name + '? This deletes all stored files for the customer.')) return
    save('withdraw', async () => {
      const result = await api.withdrawConsent(customer.id)
      return 'Consent withdrawn. Files deleted: ' + result.files_deleted + '.'
    })
  }

  function remove() {
    if (!window.confirm('Remove ' + name + ' and delete all their stored files?')) return
    save('remove', async () => {
      await api.deleteCustomer(customer.id)
      navigate('/customers')
    })
  }

  return (
    <div className="stack">
      <Alert tone={feedback?.tone}>{feedback?.message}</Alert>
      <div className="account-grid">
        <form className="card panel account-panel" onSubmit={savePortal}>
          <div className="panel-title"><Icon name="external" /><h2>Portal website</h2></div>
          <p className="muted">New fetches will use the address saved here.</p>
          <label className="field">Website address
            <input type="url" value={portal} onChange={(e) => setPortalDraft(e.target.value)} maxLength={300} disabled={!!pending} required />
          </label>
          <div><button type="submit" className="btn" disabled={!!pending || portal === customer.portal_url}>
            {pending === 'portal' ? 'Saving…' : 'Change website'}
          </button></div>
        </form>
        <form className="card panel account-panel" onSubmit={savePassword}>
          <div className="panel-title"><Icon name="lock" /><h2>Portal password</h2></div>
          <p className="muted">Saving a new password clears any existing login block.</p>
          <label className="field">New portal password
            <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" disabled={!!pending} required />
          </label>
          <div><button type="submit" className="btn" disabled={!!pending}>
            {pending === 'password' ? 'Saving…' : 'Update password'}
          </button></div>
        </form>
      </div>
      <section className="card panel consent-panel">
        <div className="panel-title"><Icon name="shield" /><h2>Consent and account removal</h2></div>
        {customer.has_consent ? (
          <p><strong>Recorded {when(customer.consent_given_at)}</strong>{customer.consent_note && <span className="muted consent-note">{customer.consent_note}</span>}</p>
        ) : (
          <p>{customer.consent_withdrawn_at ? 'Consent withdrawn ' + when(customer.consent_withdrawn_at) + '.' : 'No consent recorded.'}</p>
        )}
        <div className="button-row">
          {customer.has_consent && (
            <button type="button" className="btn btn-danger" disabled={!!pending} onClick={withdraw}>
              {pending === 'withdraw' ? 'Withdrawing consent…' : 'Withdraw consent and delete files'}
            </button>
          )}
          <button type="button" className="btn btn-danger" disabled={!!pending} onClick={remove}>
            {pending === 'remove' ? 'Removing customer…' : 'Remove customer'}
          </button>
        </div>
      </section>
    </div>
  )
}
