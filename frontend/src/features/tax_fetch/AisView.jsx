import { useMemo, useState } from 'react'
import { api } from '../../api'
import Icon from '../../components/Icon'
import { Alert, Empty, LoadError, Loading, TableScroll } from '../../components/ui'
import { bytes, rupees, when } from '../../format'
import { usePoll } from '../../hooks'

const financialYear = (period) => period.replace(/^FY\s*/, 'FY ')

function latestByPeriod(files) {
  const latest = new Map()
  for (const file of files) {
    const current = latest.get(file.period)
    if (!current || file.downloaded_at > current.downloaded_at) latest.set(file.period, file)
  }
  return [...latest.values()].sort((a, b) => b.period.localeCompare(a.period))
}

export default function AisView({ customer }) {
  const { data: files, error, refresh } = usePoll(() => api.files({ customer: customer.id, kind: 'ais' }), { interval: 5000, deps: [customer.id] })
  const years = useMemo(() => latestByPeriod(files ?? []), [files])
  const [period, setPeriod] = useState(null)
  const file = years.find((item) => item.period === period) ?? years[0]

  if (!files) return error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Looking for AIS files…</Loading>
  if (!file) {
    return (
      <>
        <Alert>{error?.message}</Alert>
        <div className="card"><Empty icon="file" title="No AIS files yet">Use <strong>Fetch AIS</strong> to collect statements for this customer.</Empty></div>
      </>
    )
  }

  return (
    <div className="stack" id="ais-view">
      <Alert>{error?.message}</Alert>
      <section className="card panel document-heading">
        <div className="document-top">
          <div className="document-name">
            <span className="feature-icon"><Icon name="file" size={22} /></span>
            <div><h2>Annual Information Statement</h2><p className="muted small">{file.filename}</p></div>
          </div>
          <div className="button-row document-controls">
            <label className="inline-label">Financial year
              <select value={file.period} onChange={(e) => setPeriod(e.target.value)} id="ais-view-fy">
                {years.map((item) => <option key={item.period} value={item.period}>{financialYear(item.period)}</option>)}
              </select>
            </label>
            <a className="btn btn-primary" href={file.download_url}>
              <Icon name="download" size={17} /> {file.filename.toLowerCase().endsWith('.json') ? 'Download JSON' : 'Download AIS'}
            </a>
          </div>
        </div>
        <p className="document-meta muted small">
          Fetched {when(file.last_confirmed_at)} · {bytes(file.size)}
          {file.last_confirmed_at !== file.downloaded_at && <> · Unchanged since {when(file.downloaded_at)}</>}
          {file.sha256 && <> · SHA-256 <code title={file.sha256}>{file.sha256.slice(0, 12)}</code></>}
        </p>
      </section>
      <AisContent key={file.id} file={file} />
    </div>
  )
}

function AisContent({ file }) {
  const { data: content, error, refresh } = usePoll(() => api.fileContent(file.id), { active: false })
  const ais = content?.data
  if (ais?.totals && typeof ais.totals === 'object') return <AisTables ais={ais} />

  if (error?.code === 'encrypted') {
    return (
      <section className="card panel">
        <div className="panel-title"><Icon name="lock" /><h2>Encrypted AIS JSON</h2></div>
        <p className="muted">Download the file and import it into the AIS Utility from the portal’s Resources menu.</p>
      </section>
    )
  }
  if (error?.code === 'not_json' || content) {
    return (
      <section className="card panel">
        <div className="panel-title"><Icon name="file" /><h2>Statement available to download</h2></div>
        <p className="muted">Open the downloaded file to read this statement.</p>
      </section>
    )
  }
  return error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Reading the statement…</Loading>
}

const array = (value) => Array.isArray(value) ? value : []
const sum = (rows, key) => rows.reduce((total, row) => total + (row[key] ?? 0), 0)

function AisTables({ ais }) {
  const salary = array(ais.salary)
  const interest = array(ais.interest)
  const dividends = array(ais.dividends)
  const totals = [
    ['Salary', ais.totals.salary], ['Interest', ais.totals.interest],
    ['Dividends', ais.totals.dividends], ['Total TDS', ais.totals.tds],
  ]

  return (
    <>
      <dl className="ais-totals" id="ais-totals">
        {totals.map(([label, value]) => (
          <div key={label} className={'card ais-total' + (label === 'Total TDS' ? ' ais-total-emphasis' : '')}>
            <dt>{label}</dt><dd>{rupees(value)}</dd>
          </div>
        ))}
      </dl>
      <StatementTable title="Salary and TDS by employer" headings={['Employer', 'TAN', 'Gross salary', 'TDS']}
                      rows={salary.map((row) => [row.employer_name, row.employer_tan, rupees(row.gross_salary), rupees(row.tds)])}
                      totals={['Total', '', rupees(sum(salary, 'gross_salary')), rupees(sum(salary, 'tds'))]} />
      <StatementTable title="Interest" headings={['Bank', 'Account', 'Amount', 'TDS']}
                      rows={interest.map((row) => [row.bank, row.account_type, rupees(row.amount), rupees(row.tds)])}
                      totals={['Total', '', rupees(sum(interest, 'amount')), rupees(sum(interest, 'tds'))]} />
      <StatementTable title="Dividends" headings={['Company', 'Amount', 'TDS']}
                      rows={dividends.map((row) => [row.company, rupees(row.amount), rupees(row.tds)])}
                      totals={['Total', rupees(sum(dividends, 'amount')), rupees(sum(dividends, 'tds'))]} />
    </>
  )
}

function StatementTable({ title, headings, rows, totals }) {
  const numeric = (index) => index >= headings.length - 2 ? 'num' : undefined

  return (
    <section className="card">
      <div className="panel-heading"><h2>{title}</h2></div>
      {rows.length ? (
        <TableScroll label={title}>
          <table className="table statement-table">
            <thead><tr>{headings.map((label, i) => <th key={label} scope="col" className={numeric(i)}>{label}</th>)}</tr></thead>
            <tbody>{rows.map((row, i) => <tr key={i}>{row.map((value, j) => <td key={j} className={numeric(j)}>{value}</td>)}</tr>)}</tbody>
            {rows.length > 1 && <tfoot><tr>{totals.map((value, j) => <td key={j} className={numeric(j)}>{value}</td>)}</tr></tfoot>}
          </table>
        </TableScroll>
      ) : <p className="panel muted">Nothing reported for this financial year.</p>}
    </section>
  )
}
