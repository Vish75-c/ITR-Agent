import { useCallback, useEffect, useState } from 'react'
import { api, startDownload } from '../api'
import { usePageId } from '../auth'
import CaptchaModal from '../components/CaptchaModal'
import { rupees } from '../format'

export default function AisPage() {
  usePageId('ais')
  const [index, setIndex] = useState(null)
  const [fy, setFy] = useState('')
  const [ais, setAis] = useState(null)
  const [error, setError] = useState(null)
  const [panelOpen, setPanelOpen] = useState(false)
  const [captchaFor, setCaptchaFor] = useState(null) // 'json' | 'pdf' | null
  const [status, setStatus] = useState(null)

  useEffect(() => {
    api.aisIndex()
      .then((d) => { setIndex(d); setFy(d.financial_years[0] ?? '') })
      .catch((e) => setError(e.message))
  }, [])

  useEffect(() => {
    if (!fy) return
    let alive = true
    setAis(null)
    api.aisDetail(fy).then((d) => alive && setAis(d)).catch((e) => alive && setError(e.message))
    return () => { alive = false }
  }, [fy])

  const finish = useCallback((res) => {
    startDownload(res.download_url, res.filename)
    setCaptchaFor(null)
    setPanelOpen(false)
    setStatus(`${res.filename} downloaded.`)
  }, [])

  async function choose(format) {
    setStatus(null)
    if (!index.captcha_required) {
      try { finish(await api.aisDownload(fy, format)) } catch (e) { setError(e.message) }
      return
    }
    setCaptchaFor(format)
  }

  const loadCaptcha = useCallback(() => api.aisCaptcha(fy, captchaFor), [fy, captchaFor])
  const submitCaptcha = useCallback(
    async (id, answer) => finish(await api.aisDownload(fy, captchaFor, id, answer)),
    [fy, captchaFor, finish],
  )
  const closeCaptcha = useCallback(() => setCaptchaFor(null), [])

  if (error) return <div className="alert alert-error" role="alert">{error}</div>
  if (!index) return <p className="muted">Loading…</p>

  return (
    <>
      <section className="page-head">
        <div>
          <h1>Annual Information Statement (AIS)</h1>
          <p className="muted">Information reported about you by employers, banks and companies.</p>
        </div>
        <div className="fy-picker">
          <label htmlFor="ais-fy-select">Financial year</label>
          <select id="ais-fy-select" value={fy} onChange={(e) => { setFy(e.target.value); setStatus(null) }}>
            {index.financial_years.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
        </div>
      </section>

      {status && <div className="alert alert-info" id="ais-download-status" role="status">{status}</div>}

      <section className="panel download-panel" id="ais-download-panel">
        <div>
          <h2>Download AIS</h2>
          <p className="muted">FY {fy} · AY {ais?.assessment_year ?? '…'}</p>
        </div>
        <div className="download-actions">
          <button type="button" className="btn btn-primary" id="ais-download" aria-expanded={panelOpen}
                  onClick={() => setPanelOpen((o) => !o)}>Download ▾</button>
          {panelOpen && (
            <div className="download-menu" role="menu">
              <button type="button" role="menuitem" className="btn" id="ais-download-json" onClick={() => choose('json')}>JSON</button>
              <button type="button" role="menuitem" className="btn" id="ais-download-pdf" onClick={() => choose('pdf')}>PDF</button>
            </div>
          )}
        </div>
      </section>

      {ais ? <AisSummary ais={ais} /> : <p className="muted">Loading AIS for FY {fy}…</p>}

      {captchaFor && (
        <CaptchaModal title={`Download AIS (${captchaFor.toUpperCase()})`}
                      load={loadCaptcha} submit={submitCaptcha} onClose={closeCaptcha} />
      )}
    </>
  )
}

function AisSummary({ ais }) {
  const t = ais.totals
  return (
    <>
      <section className="grid" id="ais-totals">
        <Tile label="Salary" value={t.salary} />
        <Tile label="Interest" value={t.interest} />
        <Tile label="Dividends" value={t.dividends} />
        <Tile label="Total TDS" value={t.tds} />
      </section>

      <AisTable id="ais-salary" title="Salary" head={['Employer', 'TAN', 'Gross salary', 'TDS']}
                rows={ais.salary.map((r) => [r.employer_name, r.employer_tan, rupees(r.gross_salary), rupees(r.tds)])} />
      <AisTable id="ais-interest" title="Interest" head={['Bank', 'Account', 'Amount', 'TDS']}
                rows={ais.interest.map((r) => [r.bank, r.account_type, rupees(r.amount), rupees(r.tds)])} />
      <AisTable id="ais-dividends" title="Dividends" head={['Company', 'Amount', 'TDS']}
                rows={ais.dividends.map((r) => [r.company, rupees(r.amount), rupees(r.tds)])} />
    </>
  )
}

function Tile({ label, value }) {
  return (
    <article className="card">
      <h2>{label}</h2>
      <p className="big num">{rupees(value)}</p>
    </article>
  )
}

function AisTable({ id, title, head, rows }) {
  const firstNum = head.length - 2
  return (
    <section className="panel stack" id={id}>
      <h2>{title}</h2>
      {rows.length ? (
        <div className="table-scroll">
          <table className="table">
            <thead><tr>{head.map((h, i) => <th key={h} className={i >= firstNum ? 'num' : ''}>{h}</th>)}</tr></thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i}>{r.map((c, j) => <td key={j} className={j >= firstNum ? 'num' : ''}>{c}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="muted">Nothing reported for this year.</p>}
    </section>
  )
}
