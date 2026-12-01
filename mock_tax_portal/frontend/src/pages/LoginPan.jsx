import { useEffect, useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { useAuth, usePageId } from '../auth'
import LoginShell from '../components/LoginShell'

export default function LoginPan() {
  usePageId('login-pan')
  const { state, setState, refresh } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [pan, setPan] = useState('')
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  // Pick up server-side changes (e.g. an OTP login that was cancelled).
  useEffect(() => { refresh() }, [refresh])

  if (state.stage === 'authenticated') return <Navigate to="/dashboard" replace />

  const notice = location.state?.message ?? (state.expired ? 'Your session has expired. Please log in again.' : null)

  async function onSubmit(e) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await api.submitPan(pan.trim().toUpperCase())
      setState({ stage: 'password', masked_pan: res.masked_pan, secure_message: res.secure_message })
      navigate('/login/password')
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <LoginShell step={1} error={error} notice={notice}>
      <h1>Log in</h1>
      <form id="pan-form" onSubmit={onSubmit} noValidate>
        <label htmlFor="pan">Enter your PAN (User ID)</label>
        <input id="pan" name="pan" type="text" value={pan} maxLength={10} autoComplete="username"
               autoCapitalize="characters" spellCheck={false} placeholder="ABCDE1234F" autoFocus required
               onChange={(e) => setPan(e.target.value.toUpperCase())} />
        <p className="hint">10 characters: 5 letters, 4 digits, 1 letter.</p>
        <button type="submit" className="btn btn-primary" id="pan-continue" disabled={busy}>Continue</button>
      </form>
    </LoginShell>
  )
}
