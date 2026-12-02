import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../../api'
import Icon from '../../components/Icon'

// The AIS picker offers three completed April–March financial years, plus the default:
// the newest 3 years the portal lists (TAX_FETCH_AIS_YEARS), as PDF (TAX_FETCH_AIS_DOCS).
function recentFinancialYears() {
  const now = new Date()
  const lastComplete = now.getMonth() >= 3 ? now.getFullYear() - 1 : now.getFullYear() - 2
  return [0, 1, 2].map((i) => {
    const year = lastComplete - i
    return year + '-' + String(year + 1).slice(-2)
  })
}

export default function FetchButtons({ customer, compact = false, onError }) {
  const navigate = useNavigate()
  const [fy, setFy] = useState('')
  const [pending, setPending] = useState(null)
  const reason = !customer.has_consent ? 'No consent recorded'
    : customer.login_blocked ? 'Update the password to enable fetching'
      : customer.active_run ? 'A run is already in progress' : undefined
  const disabled = !!(pending || reason)

  async function start(kind) {
    onError(null)
    setPending(kind)
    try {
      const body = { customer: customer.id, kind }
      if (kind === 'ais' || kind === 'both') body.fy = fy || null       // AIS year (or latest 3)
      if (kind === 'filed_returns' || kind === 'both') body.years = 0    // 0 = newest 3 AYs
      const run = await api.startRun(body)
      navigate('/runs/' + run.id)
    } catch (error) {
      onError(error.message)
      setPending(null)
    }
  }

  return (
    <div className={'fetch-buttons' + (compact ? ' fetch-compact' : '')}>
      {!compact && (
        <select aria-label="Financial year for AIS" value={fy} onChange={(e) => setFy(e.target.value)} disabled={disabled}>
          <option value="">Latest 3 AIS years</option>
          {recentFinancialYears().map((year) => <option key={year} value={year}>FY {year}</option>)}
        </select>
      )}
      {/* One click fetches both AIS and filed returns in a single login (saves the second login). */}
      <button type="button" className={'btn ' + (compact ? 'btn-sm' : 'btn-primary')} data-action="fetch-both"
              disabled={disabled} title={reason} onClick={() => start('both')}>
        {!compact && <Icon name="download" size={17} />}{pending === 'both' ? 'Starting…' : 'Fetch AIS + returns'}
      </button>
      <button type="button" className={'btn' + (compact ? ' btn-sm btn-soft' : '')} data-action="fetch-ais"
              disabled={disabled} title={reason} onClick={() => start('ais')}>
        {pending === 'ais' ? 'Starting AIS…' : 'Fetch AIS only'}
      </button>
      <button type="button" className={'btn' + (compact ? ' btn-sm' : '')} data-action="fetch-returns" disabled={disabled}
              title={reason} onClick={() => start('filed_returns')}>
        {pending === 'filed_returns' ? 'Starting returns…' : 'Returns only'}
      </button>
    </div>
  )
}
