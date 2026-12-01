import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../../api'
import Icon from '../../components/Icon'
import { Alert, Empty, LoadError, Loading, TableScroll } from '../../components/ui'
import { bytes, rupees, when } from '../../format'
import { usePoll } from '../../hooks'

const financialYear = (period) => period.replace(/^FY\s*/, 'FY ')
const yearAnchor = (period) => 'ais-' + period.replace(/[^A-Za-z0-9-]/g, '')

// One entry per financial year with its newest JSON and newest PDF, newest year first.
function byYear(files) {
  const years = new Map()
  for (const file of files) {
    const slot = file.kind === 'ais_pdf' ? 'pdf' : 'json'
    const year = years.get(file.period) ?? { period: file.period }
    if (!year[slot] || file.downloaded_at > year[slot].downloaded_at) year[slot] = file
    years.set(file.period, year)
  }
  return [...years.values()]
    .map((year) => ({ ...year, main: year.json ?? year.pdf }))
    .sort((a, b) => b.period.localeCompare(a.period))
}

const loadAisFiles = (customerId) => Promise.all([
  api.files({ customer: customerId, kind: 'ais' }),
  api.files({ customer: customerId, kind: 'ais_pdf' }),
]).then(([json, pdf]) => [...json, ...pdf])

// The content of every year's file, read once per file. A failed read (not "encrypted" or
// "not JSON", which are answers) is retried on the next poll of the file list.
function useContents(files) {
  const [contents, setContents] = useState({})
  const started = useRef(new Set())

  useEffect(() => {
    for (const file of files) {
      if (started.current.has(file.id)) continue
      started.current.add(file.id)
      api.fileContent(file.id)
        .then((content) => setContents((all) => ({ ...all, [file.id]: { data: content?.data ?? null } })))
        .catch((error) => {
          if (error?.code !== 'encrypted' && error?.code !== 'not_json') started.current.delete(file.id)
          setContents((all) => ({ ...all, [file.id]: { error } }))
        })
    }
  }, [files])

  return contents
}

function contentState(year, entry) {
  if (!year.json) return { state: 'pdf', label: 'PDF only', tone: 'neutral', title: 'The JSON was not fetched for this year' }
  if (!entry) return { state: 'checking', label: 'Checking…', tone: 'neutral' }
  const data = entry.data
  if (data?.totals && typeof data.totals === 'object') return { state: 'readable', label: 'Readable', tone: 'good' }
  if (entry.error?.code === 'encrypted') {
    return { state: 'encrypted', label: 'Encrypted', tone: 'info', title: 'Open it in the AIS Utility' }
  }
  if (entry.error && entry.error.code !== 'not_json') {
    return { state: 'error', label: 'Could not read', tone: 'bad', title: entry.error.message }
  }
  return { state: 'file', label: 'Download to view', tone: 'neutral' }
}

export default function AisView({ customer }) {
  const { data: files, error, refresh } = usePoll(() => loadAisFiles(customer.id), { interval: 5000, deps: [customer.id] })
  const years = useMemo(() => byYear(files ?? []), [files])
  const jsonFiles = useMemo(() => years.map((year) => year.json).filter(Boolean), [years])
  const contents = useContents(jsonFiles)

  if (!files) return error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Looking for AIS files…</Loading>
  if (!years.length) {
    return (
      <>
        <Alert>{error?.message}</Alert>
        <div className="card"><Empty icon="file" title="No AIS files yet">Use <strong>Fetch AIS</strong> to collect statements for this customer.</Empty></div>
      </>
    )
  }

  const states = Object.fromEntries(years.map((year) => [year.period, contentState(year, year.json && contents[year.json.id])]))
  const readable = years.filter((year) => states[year.period].state === 'readable')
  const encrypted = years.filter((year) => states[year.period].state === 'encrypted')
  const hasPdf = years.some((year) => year.pdf)
  const newest = years[0]
  const oldest = years[years.length - 1]

  return (
    <div className="stack" id="ais-view">
      <Alert>{error?.message}</Alert>
      <section className="card">
        <div className="panel-heading">
          <div className="document-name">
            <span className="feature-icon"><Icon name="file" size={22} /></span>
            <div>
              <h2>Annual Information Statement</h2>
              <p className="muted">
                {years.length === 1
                  ? financialYear(newest.period)
                  : `${years.length} financial years, ${financialYear(oldest.period)} to ${financialYear(newest.period)}`}
              </p>
            </div>
          </div>
        </div>
        <TableScroll label="AIS by financial year">
          <table className="table ais-years-table mobile-table" role="table" id="ais-years">
            <thead role="rowgroup">
              <tr role="row">
                <th scope="col" role="columnheader">Financial year</th>
                <th scope="col" role="columnheader">Fetched</th>
                <th scope="col" role="columnheader" className="num">Size</th>
                <th scope="col" role="columnheader">Contents</th>
                <th scope="col" role="columnheader"><span className="sr-only">Download</span></th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {years.map((year) => {
                const fy = financialYear(year.period)
                const { state, label, tone, title } = states[year.period]
                const { main } = year
                const docs = [['JSON', year.json], ['PDF', year.pdf]].filter(([, file]) => file)
                return (
                  <tr key={year.period} data-period={year.period} role="row">
                    <td className="strong nowrap ais-col-year" role="cell">
                      {state === 'readable' ? <a href={'#' + yearAnchor(year.period)}>{fy}</a> : fy}
                    </td>
                    <td className="ais-col-fetched" role="cell">
                      <span className="mobile-cell-label">Fetched</span>
                      <div className="cell-lines">
                        <span>{when(main.last_confirmed_at)}</span>
                        {main.last_confirmed_at !== main.downloaded_at && (
                          <span className="muted small">Unchanged since {when(main.downloaded_at)}</span>
                        )}
                      </div>
                    </td>
                    <td className="num ais-col-size" role="cell">
                      <span className="mobile-cell-label">Size</span>
                      <div className="cell-lines">
                        {docs.map(([kind, file]) => (
                          <span key={kind}>{docs.length > 1 && <span className="muted">{kind} </span>}{bytes(file.size)}</span>
                        ))}
                      </div>
                    </td>
                    <td className="ais-col-state" role="cell"><span className={'badge badge-' + tone} title={title}>{label}</span></td>
                    <td className="align-right ais-col-file" role="cell">
                      <div className="doc-buttons ais-doc-buttons">
                        {docs.map(([kind, file]) => (
                          <a key={kind} className="btn btn-sm" href={file.download_url} aria-label={`Download AIS ${kind} for ${fy}`}
                             title={file.filename + (file.sha256 ? ' · SHA-256 ' + file.sha256.slice(0, 12) : '')}>
                            <Icon name="download" size={15} /> {kind}
                          </a>
                        ))}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </TableScroll>
      </section>

      {(encrypted.length > 0 || hasPdf) && (
        <section className="card panel ais-open-note">
          <div className="panel-title"><Icon name="lock" /><h2>Opening the files</h2></div>
          {encrypted.length > 0 && (
            <p className="muted">
              <strong>JSON:</strong>{' '}
              {encrypted.length === years.length
                ? 'the portal encrypts its AIS JSON files.'
                : `the portal encrypts the AIS JSON for ${encrypted.map((year) => financialYear(year.period)).join(', ')}.`}
              {' '}Import it into the AIS Utility from the portal’s Resources menu.
            </p>
          )}
          {hasPdf && (
            <p className="muted">
              <strong>PDF:</strong> the portal’s AIS PDF opens with a password: the PAN in lower case followed by
              the date of birth as DDMMYYYY (for example <code>abcde1234f01011990</code>).
            </p>
          )}
        </section>
      )}

      {readable.map((year, i) => (
        <section key={year.period} className="stack ais-year" id={yearAnchor(year.period)} data-period={year.period}>
          <div className="ais-year-heading">
            <h2>{financialYear(year.period)}</h2>
            <span className="muted small">{year.json.filename}</span>
          </div>
          <AisTables ais={contents[year.json.id].data} totalsId={i === 0 ? 'ais-totals' : undefined} />
        </section>
      ))}
    </div>
  )
}

const array = (value) => Array.isArray(value) ? value : []
const sum = (rows, key) => rows.reduce((total, row) => total + (row[key] ?? 0), 0)

function AisTables({ ais, totalsId }) {
  const salary = array(ais.salary)
  const interest = array(ais.interest)
  const dividends = array(ais.dividends)
  const totals = [
    ['Salary', ais.totals.salary], ['Interest', ais.totals.interest],
    ['Dividends', ais.totals.dividends], ['Total TDS', ais.totals.tds],
  ]

  return (
    <>
      <dl className="ais-totals" id={totalsId}>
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
