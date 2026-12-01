import { useCallback, useEffect, useState } from 'react'
import { api, startDownload } from '../api'
import { usePageId } from '../auth'
import CaptchaModal from '../components/CaptchaModal'

const DOCS = [
  { doc: 'form', label: 'Download Form' },
  { doc: 'receipt', label: 'Download Receipt' },
  { doc: 'json', label: 'Download JSON' },
]

export default function FiledReturnsPage() {
  usePageId('filed-returns')
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [pending, setPending] = useState(null) // { ack, doc } while the CAPTCHA is open
  const [status, setStatus] = useState(null)

  useEffect(() => {
    api.filedReturns().then(setData).catch((e) => setError(e.message))
  }, [])

  const finish = useCallback((res) => {
    startDownload(res.download_url, res.filename)
    setPending(null)
    setStatus(`${res.filename} downloaded.`)
  }, [])

  async function download(ack, doc) {
    setStatus(null)
    setError(null)
    if (data.captcha_for.includes(doc)) {
      setPending({ ack, doc })
      return
    }
    try { finish(await api.returnDownload(ack, doc)) } catch (e) { setError(e.message) }
  }

  const loadCaptcha = useCallback(() => api.returnCaptcha(pending.ack, pending.doc), [pending])
  const submitCaptcha = useCallback(
    async (id, answer) => finish(await api.returnDownload(pending.ack, pending.doc, id, answer)),
    [pending, finish],
  )
  const closeCaptcha = useCallback(() => setPending(null), [])

  if (!data) return error ? <div className="alert alert-error" role="alert">{error}</div> : <p className="muted">Loading…</p>

  return (
    <>
      <nav className="breadcrumb" aria-label="Breadcrumb">e-File › Income Tax Returns › <strong>View Filed Returns</strong></nav>
      <section className="page-head">
        <div>
          <h1>View Filed Returns</h1>
          <p className="muted">Returns you have filed, newest first.</p>
        </div>
      </section>

      {status && <div className="alert alert-info" id="returns-download-status" role="status">{status}</div>}
      {error && <div className="alert alert-error" role="alert">{error}</div>}

      {data.returns.length === 0 && <p className="muted" id="no-returns">You have not filed any returns yet.</p>}

      <div className="returns" id="filed-returns-list">
        {data.returns.map((r) => (
          <article key={r.ack_no} className="panel return-card" id={`return-${r.assessment_year}`}
                   data-ay={r.assessment_year} data-ack={r.ack_no} data-form={r.itr_form}>
            <header className="return-head">
              <h2>AY <span data-field="assessment-year">{r.assessment_year}</span></h2>
              <span className="badge" data-field="status">{r.status}</span>
            </header>
            <dl className="return-fields">
              <div><dt>ITR form</dt><dd data-field="itr-form">{r.itr_form}</dd></div>
              <div><dt>Filing type</dt><dd data-field="filing-type">{r.filing_type}</dd></div>
              <div><dt>Filed on</dt><dd data-field="filing-date">{r.filing_date}</dd></div>
              <div><dt>Acknowledgement no.</dt><dd className="mono" data-field="ack-no">{r.ack_no}</dd></div>
            </dl>
            <div className="return-actions">
              {DOCS.map(({ doc, label }) => (
                <button key={doc} type="button" className={`btn download-${doc}`} id={`download-${doc}-${r.ack_no}`}
                        onClick={() => download(r.ack_no, doc)}>{label}</button>
              ))}
            </div>
          </article>
        ))}
      </div>

      {pending && (
        <CaptchaModal title={`${DOCS.find((d) => d.doc === pending.doc).label} · ${pending.ack}`}
                      load={loadCaptcha} submit={submitCaptcha} onClose={closeCaptcha} />
      )}
    </>
  )
}
