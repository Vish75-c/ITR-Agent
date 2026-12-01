import { useEffect, useRef, useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth, usePageId } from '../auth'
import LoginShell from '../components/LoginShell'

export default function LoginPassword() {
  usePageId('login-password')
  const { state, setState } = useAuth()
  const navigate = useNavigate()
  const [confirmed, setConfirmed] = useState(false)
  const [password, setPassword] = useState('')
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const pwRef = useRef(null)

  useEffect(() => { if (confirmed) pwRef.current?.focus() }, [confirmed])

  if (state.stage === 'loading') return <p className="muted">Loading…</p>
  if (state.stage === 'authenticated') return <Navigate to="/dashboard" replace />
  if (state.stage === 'otp') return <Navigate to="/login/otp" replace />
  if (state.stage !== 'password') return <Navigate to="/login" replace />

  async function onSubmit(e) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await api.submitPassword(password, confirmed)
      if (res.next === 'otp') {
        setState({ stage: 'otp', masked_mobile: res.masked_mobile })
        navigate('/login/otp')
      } else {
        setState({ stage: 'authenticated', user: res.user })
        navigate('/dashboard', { replace: true })
      }
    } catch (err) {
      if (err.code === 'account_locked') {
        // The locked page refreshes the auth state itself; changing it here would
        // trigger this page's own redirect to /login before the navigation lands.
        navigate('/locked', { replace: true, state: { message: err.message } })
        return
      }
      setError(err.message)
      setPassword('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <LoginShell step={2} error={error}>
      <h1>Enter your password</h1>
      <p className="muted">User ID: <strong id="masked-pan">{state.masked_pan}</strong> · <Link to="/login">Change</Link></p>
      <form id="password-form" onSubmit={onSubmit}>
        <div className="secure-message">
          <span className="secure-label">Your secure access message</span>
          <span className="secure-text" id="secure-message-text">{state.secure_message}</span>
        </div>
        <label className="checkbox">
          <input type="checkbox" id="secure-message-confirm" checked={confirmed}
                 onChange={(e) => setConfirmed(e.target.checked)} />
          Please confirm your secure access message
        </label>
        <label htmlFor="password">Password</label>
        <input id="password" name="password" type="password" ref={pwRef} autoComplete="current-password"
               value={password} onChange={(e) => setPassword(e.target.value)} disabled={!confirmed} required />
        <button type="submit" className="btn btn-primary" id="login-button" disabled={!confirmed || busy}>Login</button>
      </form>
    </LoginShell>
  )
}
