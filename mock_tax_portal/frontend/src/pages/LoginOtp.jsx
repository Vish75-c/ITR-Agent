import { useState } from 'react'
import { Navigate, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth, usePageId } from '../auth'
import LoginShell from '../components/LoginShell'

export default function LoginOtp() {
  usePageId('login-otp')
  const { state, setState } = useAuth()
  const navigate = useNavigate()
  const [otp, setOtp] = useState('')
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  if (state.stage === 'loading') return <p className="muted">Loading…</p>
  if (state.stage === 'authenticated') return <Navigate to="/dashboard" replace />
  if (state.stage !== 'otp') return <Navigate to="/login" replace />

  async function onSubmit(e) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await api.submitOtp(otp)
      setState({ stage: 'authenticated', user: res.user })
      navigate('/dashboard', { replace: true })
    } catch (err) {
      if (err.code === 'otp_attempts_exceeded') {
        // LoginPan refreshes the auth state on mount (see LoginPassword for why).
        navigate('/login', { replace: true, state: { message: err.message } })
        return
      }
      setError(err.message)
      setOtp('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <LoginShell step={3} showOtp error={error}>
      <h1>Verify with OTP</h1>
      <p className="muted">We sent a 6-digit OTP to your registered mobile <strong>{state.masked_mobile}</strong>.</p>
      <form id="otp-form" onSubmit={onSubmit}>
        <label htmlFor="otp">Enter OTP</label>
        <input id="otp" name="otp" type="text" inputMode="numeric" maxLength={6} autoComplete="one-time-code"
               autoFocus required value={otp} onChange={(e) => setOtp(e.target.value.replace(/\D/g, ''))} />
        <button type="submit" className="btn btn-primary" id="otp-continue" disabled={busy || otp.length !== 6}>Continue</button>
      </form>
    </LoginShell>
  )
}
