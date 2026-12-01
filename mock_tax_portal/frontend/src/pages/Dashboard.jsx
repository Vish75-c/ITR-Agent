import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { usePageId } from '../auth'
import NoticeModal from '../components/NoticeModal'

export default function Dashboard() {
  usePageId('dashboard')
  const navigate = useNavigate()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    let alive = true
    api.dashboard().then((d) => alive && setData(d)).catch((e) => alive && setError(e.message))
    return () => { alive = false }
  }, [])

  async function dismissNotice(next) {
    await api.dismissNotice()
    setData((d) => ({ ...d, show_notice: false }))
    if (next) navigate(next)
  }

  if (error) return <div className="alert alert-error" role="alert">{error}</div>
  if (!data) return <p className="muted">Loading dashboard…</p>

  const { user, latest_return: latest, latest_ais_fy: aisFy, filed_returns: returns } = data

  return (
    <>
      <section className="welcome">
        <h1 id="welcome-heading">Welcome back, {user.name}</h1>
        <p className="muted">PAN <strong id="dashboard-pan">{user.pan}</strong>{data.login_at && <> · Logged in {data.login_at}</>}</p>
      </section>

      <section className="grid">
        <article className="card" id="card-filing-status">
          <h2>Return filing status</h2>
          {latest ? (
            <>
              <p className="big">AY {latest.assessment_year}</p>
              <p><span className="badge">{latest.status}</span></p>
              <p className="muted">{latest.itr_form} · filed {latest.filing_date}</p>
              <Link className="link" to="/efile/income-tax-returns/filed">View filed returns →</Link>
            </>
          ) : <p className="muted">No returns filed yet.</p>}
        </article>

        <article className="card" id="card-ais">
          <h2>Annual Information Statement</h2>
          {aisFy && <p className="big">FY {aisFy}</p>}
          <p className="muted">Salary, TDS, interest and dividends reported for you.</p>
          <Link className="btn btn-primary" id="dashboard-ais-button" to="/ais">Annual Information Statement</Link>
        </article>

        <article className="card" id="card-pending">
          <h2>Pending actions</h2>
          <p className="big">{data.pending_actions}</p>
          <p className="muted">No pending actions or outstanding demands.</p>
        </article>
      </section>

      <section className="panel">
        <h2>Recent filings</h2>
        {returns.length ? (
          <div className="table-scroll">
            <table className="table" id="recent-filings">
              <thead>
                <tr><th>Assessment year</th><th>Form</th><th>Filed on</th><th>Acknowledgement no.</th><th>Status</th></tr>
              </thead>
              <tbody>
                {returns.map((r) => (
                  <tr key={r.ack_no}>
                    <td>{r.assessment_year}</td><td>{r.itr_form}</td><td>{r.filing_date}</td>
                    <td className="mono">{r.ack_no}</td><td>{r.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <p className="muted">No filings.</p>}
      </section>

      {data.show_notice && <NoticeModal onReview={() => dismissNotice('/profile')} onLater={() => dismissNotice(null)} />}
    </>
  )
}
