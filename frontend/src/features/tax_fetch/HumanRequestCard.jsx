import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../../api'
import Icon from '../../components/Icon'
import { Alert } from '../../components/ui'
import { time } from '../../format'

export default function HumanRequestCard({ request, onAnswered, showRun = true }) {
  const [answer, setAnswer] = useState('')
  const [error, setError] = useState(null)
  const [submitting, setSubmitting] = useState(false)
  const [sent, setSent] = useState(false)
  const captcha = request.kind === 'captcha'
  const left = Math.max(0, Math.ceil((new Date(request.expires_at).getTime() - Date.now()) / 1000))
  const expired = left === 0
  const remaining = Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0')

  async function onSubmit(event) {
    event.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      await api.answer(request.id, answer)
      setSent(true)
      await onAnswered()
    } catch (err) {
      setError(err.message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <form className="card panel human-card" onSubmit={onSubmit} data-request={request.id}>
      <div className="human-heading">
        <span className="feature-icon"><Icon name={captcha ? 'shield' : 'lock'} size={22} /></span>
        <div>
          <h2>{captcha ? 'CAPTCHA verification' : 'One-time password'}</h2>
          <div className="human-meta">
            <span>{request.customer_name || request.pan}</span>
            {request.customer_name && <span className="mono muted">{request.pan}</span>}
            {showRun && <Link to={'/runs/' + request.run}>Run #{request.run} <Icon name="chevron" size={15} /></Link>}
          </div>
        </div>
        <span className="badge badge-warn human-time" title={'Expires at ' + time(request.expires_at)}>
          {expired ? 'Expired' : remaining + ' left'}
        </span>
      </div>
      <p>{request.prompt}</p>
      {captcha && request.image_url && <img src={request.image_url} alt="CAPTCHA characters from the portal" className="captcha-img" />}
      <Alert>{error}</Alert>
      {sent ? <Alert tone="good">Answer sent.</Alert> : (
        <fieldset disabled={submitting || expired} className="human-response">
          <label className="field">{captcha ? 'CAPTCHA answer' : 'One-time password'}
            <input value={answer} autoComplete={captcha ? 'off' : 'one-time-code'} inputMode={captcha ? 'text' : 'numeric'}
                   spellCheck={false} maxLength={captcha ? 6 : 8} required
                   onChange={(e) => setAnswer(captcha ? e.target.value.toUpperCase() : e.target.value)} />
          </label>
          <button type="submit" className="btn btn-primary" disabled={!answer.trim()}>{submitting ? 'Sending…' : 'Send to agent'}</button>
        </fieldset>
      )}
    </form>
  )
}
