import { api } from '../../api'
import Icon from '../../components/Icon'
import { Alert, Empty, LoadError, Loading, TableScroll } from '../../components/ui'
import { day, when } from '../../format'
import { usePoll } from '../../hooks'

// itr_form: the portal's own ITR PDF (only when TAX_FETCH_RETURN_DOCS includes form);
// itr_form_json: the ITR PDF built here from the JSON, marked inside as not the portal's copy.
const documents = [
  ['itr_form', 'Filed ITR', 'The ITR PDF downloaded from the portal'],
  ['itr_form_json', 'ITR (from JSON)', 'Built from the filed JSON. Not the portal\'s copy; the ITR-V is the official acknowledgement'],
  ['itr_receipt', 'ITR-V', 'The ITR-V acknowledgement downloaded from the portal'],
  ['itr_json', 'JSON', 'The filed return data downloaded from the portal'],
]

function ReturnFiles({ files, year }) {
  if (!files.length) return <span className="muted">No files downloaded</span>

  const newest = files.reduce((latest, file) => file.last_confirmed_at > latest.last_confirmed_at ? file : latest)
  const lastChange = files.reduce((latest, file) => file.downloaded_at > latest.downloaded_at ? file : latest)

  return (
    <>
      <div className="doc-buttons">
        {documents.map(([kind, label, about]) => {
          const versions = files.filter((file) => file.kind === kind)
            .sort((a, b) => b.downloaded_at.localeCompare(a.downloaded_at))
          const [file] = versions
          if (!file) return null

          return (
            <a key={kind} className="btn btn-sm" href={file.download_url} title={about + ' · ' + file.filename}
               aria-label={'Download ' + label + ' for AY ' + year}>
              <Icon name="download" size={15} /> {label}
              {versions.length > 1 && <span className="versions">v{versions.length}</span>}
            </a>
          )
        })}
      </div>
      <p className="muted small return-note">
        Fetched {when(newest.last_confirmed_at)}
        {newest.last_confirmed_at !== lastChange.downloaded_at && <> · Unchanged since {when(lastChange.downloaded_at)}</>}
      </p>
    </>
  )
}

export default function FiledReturnsView({ customer }) {
  const { data: returns, error, refresh } = usePoll(() => api.filedReturns(customer.id), { interval: 5000, deps: [customer.id] })
  if (!returns) return error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Looking for filed returns…</Loading>

  return (
    <>
      <Alert>{error?.message}</Alert>
      <section className="card" id="filed-returns-view">
        <div className="panel-heading">
          <div><h2>Filed returns</h2><p className="muted">Returns and available files by assessment year.</p></div>
        </div>
        {returns.length ? (
          <TableScroll label="Filed returns by assessment year">
            <table className="table returns-table mobile-table" role="table">
              <thead role="rowgroup">
                <tr role="row">
                  <th scope="col" role="columnheader">Assessment year</th><th scope="col" role="columnheader">Form</th>
                  <th scope="col" role="columnheader">Filed on</th><th scope="col" role="columnheader">Acknowledgement no.</th>
                  <th scope="col" role="columnheader">Status</th><th scope="col" role="columnheader">Files</th>
                </tr>
              </thead>
              <tbody role="rowgroup">
                {returns.map((item) => (
                  <tr key={item.id} data-ay={item.assessment_year} role="row">
                    <td className="strong nowrap return-year" role="cell">AY {item.assessment_year}</td>
                    <td className="return-form" role="cell">
                      <span className="mobile-cell-label">Form</span>
                      <div className="cell-lines">
                        <span>{item.itr_form || '—'}</span>
                        {item.filing_type && item.filing_type !== 'Original' && <span className="muted small">{item.filing_type}</span>}
                      </div>
                    </td>
                    <td className="return-date" role="cell"><span className="mobile-cell-label">Filed on</span><span>{day(item.filing_date)}</span></td>
                    <td className="return-ack" role="cell"><span className="mobile-cell-label">Acknowledgement no.</span><span className="mono">{item.ack_no || '—'}</span></td>
                    <td className="return-status" role="cell">{item.status?.replace(/^\d+\s+/, '') || '—'}</td>
                    <td className="return-files" role="cell"><ReturnFiles files={item.files} year={item.assessment_year} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableScroll>
        ) : (
          <Empty icon="files" title="No filed returns yet">Use <strong>Fetch filed returns</strong> to collect this customer’s returns.</Empty>
        )}
      </section>
    </>
  )
}
