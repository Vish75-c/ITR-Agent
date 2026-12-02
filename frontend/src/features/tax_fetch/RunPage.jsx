import { Link, useParams } from 'react-router-dom'
import { api } from '../../api'
import Icon from '../../components/Icon'
import { Alert, LoadError, Loading, PageHeader, StatusBadge, TableScroll } from '../../components/ui'
import { bytes, host, secs, time, when } from '../../format'
import { usePoll } from '../../hooks'
import HumanRequestCard from './HumanRequestCard'
import { ACTIVE, KIND_LABEL, STAGES, stageTimes } from './stages'

const ERROR_HELP = {
  wrong_password: 'Update the portal password on the customer’s Account tab.',
  account_locked: 'Check the account’s status on the portal before starting another run.',
  captcha_rejected: 'The portal rejected the CAPTCHA answer.',
  human_timeout: 'The verification request expired before it received an answer.',
  llm_unsure: 'The agent could not identify the next control on the page.',
  unexpected_screen: 'The agent reached an unexpected screen.',
  file_check_failed: 'A downloaded file failed validation.',
  rate_limited: 'The portal limited the number of requests.',
  portal_unreachable: 'Check the website address in the customer’s Account tab.',
}

const shouldPoll = (run) => !run || ACTIVE.includes(run.status)

function StageTrack({ run }) {
  const times = stageTimes(run)
  const current = STAGES.findIndex((stage) => stage.id === run.stage)
  const failed = run.status === 'stopped' || run.status === 'failed'
  const sawCaptcha = run.steps.some((step) => step.step === 'captcha')

  return (
    <ol className="stages" aria-label="Run stages">
      {STAGES.map((stage, index) => {
        const passed = index < current || run.status === 'done'
        let state = 'pending'
        if (passed) state = stage.id === 'captcha' && !sawCaptcha ? 'skipped' : 'done'
        else if (index === current) state = failed ? 'failed' : run.status === 'needs_you' ? 'waiting' : 'current'

        return (
          <li key={stage.id} className={'stage stage-' + state} data-stage={stage.id} aria-current={index === current ? 'step' : undefined}>
            <span className="stage-dot" aria-hidden="true">
              {state === 'done' && <Icon name="check" size={16} />}
              {state === 'failed' && <Icon name="close" size={16} />}
              {state === 'waiting' && <Icon name="clock" size={16} />}
              {state === 'current' && <span />}
              {state === 'skipped' && '–'}
            </span>
            <span className="stage-label">{stage.label}</span>
            <span className="stage-time">{state === 'skipped' ? 'Not needed' : (state !== 'pending' && times[stage.id] > 0 ? secs(times[stage.id]) : '')}</span>
          </li>
        )
      })}
    </ol>
  )
}

export default function RunPage() {
  const { id } = useParams()
  const { data: run, error, refresh } = usePoll(() => api.run(id), { interval: 1000, deps: [id], active: shouldPoll })

  return (
    <>
      <nav className="crumbs" aria-label="Breadcrumb"><Link to="/runs"><Icon name="back" size={16} /> Runs</Link></nav>
      {run ? (
        <RunDetails run={run} error={error} refresh={refresh} />
      ) : error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Loading run…</Loading>}
    </>
  )
}

function RunDetails({ run, error, refresh }) {
  const active = ACTIVE.includes(run.status)
  const scope = run.kind === 'both'
    ? 'AIS + filed returns'
    : run.kind === 'ais'
      ? (run.params?.fy ? 'FY ' + run.params.fy : 'All financial years')
      : (run.params?.years ? 'Last ' + run.params.years + ' years' : 'All filed returns')
  const title = (KIND_LABEL[run.kind] ?? run.kind) + ' run #' + run.id

  return (
    <>
      <PageHeader title={title} actions={<div className="run-status" role="status"><StatusBadge status={run.status} /></div>}>
        <div className="customer-summary">
          <Link to={'/customers/' + run.customer}>{run.customer_name || run.pan}</Link>
          {run.customer_name && <span className="mono muted">{run.pan}</span>}
        </div>
      </PageHeader>
      <Alert>{error?.message}</Alert>

      {run.waiting_for && <HumanRequestCard key={run.waiting_for.id} request={run.waiting_for} onAnswered={refresh} showRun={false} />}

      <section className="card panel progress-panel" id="run-progress">
        <div className="panel-title"><Icon name="activity" /><h2>Run progress</h2>{active && <span className="live">Live</span>}</div>
        <StageTrack run={run} />
        <dl className="run-meta">
          <div><dt>Scope</dt><dd>{scope}</dd></div>
          <div><dt>Portal</dt><dd title={run.portal_url}>{host(run.portal_url)}</dd></div>
          <div><dt>Requested by</dt><dd>{run.requested_by ?? 'System'}</dd></div>
          <div><dt>Requested at</dt><dd>{when(run.created_at)}</dd></div>
          <div><dt>Duration</dt><dd>{secs(run.seconds) || '—'}</dd></div>
        </dl>
      </section>

      {(run.status === 'stopped' || run.status === 'failed') && (
        <section className="card panel stop-card" id="run-stopped">
          <div className="panel-title"><Icon name="warning" /><h2>{run.status === 'stopped' ? 'Run stopped' : 'Run failed'}</h2></div>
          {run.error_code && <p><code>{run.error_code}</code></p>}
          {run.error_message && <p>{run.error_message}</p>}
          {ERROR_HELP[run.error_code] && ERROR_HELP[run.error_code] !== run.error_message && (
            <p className="muted">{ERROR_HELP[run.error_code]}</p>
          )}
          {run.screenshot_url && (
            <details className="run-screenshot">
              <summary>View portal screenshot</summary>
              <img src={run.screenshot_url} alt="Portal screen at the point the run stopped" loading="lazy" />
            </details>
          )}
        </section>
      )}

      {run.status === 'done' && <RunResult run={run} />}
      <RunSteps run={run} active={active} />
    </>
  )
}

function RunSteps({ run, active }) {
  const steps = run.steps.filter((step, index) => step.status !== 'running' || (active && index === run.steps.length - 1))

  return (
    <section className="card">
      <div className="panel-heading"><h2>Step log</h2></div>
      <TableScroll label="Run step log">
        <table className="table steps-table mobile-table" id="run-steps" role="table">
          <thead role="rowgroup"><tr role="row">
            <th scope="col" role="columnheader">Time</th><th scope="col" role="columnheader">Step</th><th scope="col" role="columnheader">Status</th>
            <th scope="col" role="columnheader">Detail</th><th scope="col" role="columnheader" className="num">Duration</th>
          </tr></thead>
          <tbody role="rowgroup">
            {steps.map((step) => (
              <tr key={step.id} className={'step-' + step.status} role="row">
                <td className="step-time mono muted nowrap" title={when(step.created_at)} role="cell">{time(step.created_at)}</td>
                <td className="step-name" role="cell">{step.step === 'llm' ? <span className="badge badge-ai">LLM</span> : step.step.replaceAll('_', ' ')}</td>
                <td className="step-status" role="cell">{step.status === 'running' ? <span className="live">In progress</span> : step.status}</td>
                <td className="step-detail" role="cell">{step.detail}</td>
                <td className="step-duration num" role="cell">{secs(step.seconds) || '—'}</td>
              </tr>
            ))}
            {steps.length === 0 && (
              <tr role="row" className="steps-empty"><td role="cell" colSpan={5} className="muted">{active ? 'Waiting for the first step…' : 'No steps recorded.'}</td></tr>
            )}
          </tbody>
        </table>
      </TableScroll>
    </section>
  )
}

function RunResult({ run }) {
  const summary = run.summary ?? {}
  const periods = Array.isArray(summary.years) ? summary.years : []
  const legacy = run.kind === 'ais' && summary.fy
  const isAis = run.kind === 'ais'
  const fileCount = summary.files ?? run.files.length

  return (
    <section className="card panel result-card" id="run-result">
      <div className="panel-title"><Icon name="folder" /><h2>Fetch result</h2></div>
      {legacy ? (
        <p>AIS for FY {summary.fy} · {summary.unchanged ? 'Unchanged' : 'Saved'} · {bytes(summary.size)}
          {summary.sha256 && <> · SHA-256 <code title={summary.sha256}>{summary.sha256.slice(0, 16)}</code></>}
        </p>
      ) : (
        <div className="stack result-summary">
          <div className="button-row">
            <span><strong>{fileCount}</strong> {fileCount === 1 ? 'file' : 'files'}</span>
            {summary.new != null && <span className="badge badge-good">{summary.new} new</span>}
            {summary.unchanged != null && <span className="badge badge-neutral">{summary.unchanged} unchanged</span>}
          </div>
          {periods.length > 0 && <p className="muted">{run.kind === 'both' ? 'Years' : isAis ? 'Financial years' : 'Assessment years'} · {periods.join(', ')}</p>}
        </div>
      )}
      {summary.failed?.length > 0 && (
        <div id="run-missed"><Alert tone="warn">Could not fetch {summary.failed.join(', ')}. Start another fetch to retry.</Alert></div>
      )}
      {run.llm_calls > 0 && (
        <p className="muted small">The agent requested navigation help {run.llm_calls} {run.llm_calls === 1 ? 'time' : 'times'}.</p>
      )}
      {run.files.length > 0 && (
        <ul className="file-list">
          {run.files.map((file) => (
            <li key={file.id}>
              <span className="feature-icon"><Icon name="file" size={19} /></span>
              <div className="file-info">
                <strong>{file.filename}</strong>
                <p className="muted small">{file.period} · {bytes(file.size)} · <code title={file.sha256}>{file.sha256.slice(0, 12)}</code></p>
              </div>
              <a className="btn btn-sm" href={file.download_url} aria-label={'Download ' + file.filename}><Icon name="download" size={16} /> Download</a>
            </li>
          ))}
        </ul>
      )}
      <Link className="btn btn-sm btn-soft" to={'/customers/' + run.customer + '?tab=' + (isAis ? 'ais' : 'returns')}>
        {isAis ? 'Open AIS view' : 'Open filed returns'} <Icon name="arrow" size={17} />
      </Link>
    </section>
  )
}
