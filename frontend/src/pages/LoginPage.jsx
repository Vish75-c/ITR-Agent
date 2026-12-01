import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth'
import documentImage from '../assets/tax-documents.webp'
import Brand from '../components/Brand'
import Icon from '../components/Icon'
import { Alert } from '../components/ui'

export default function LoginPage() {
  const { login } = useAuth()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => { window.scrollTo(0, 0) }, [])

  async function onSubmit(event) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await login(username, password)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="login-page">
      <div className="login-main">
        <div className="login-brand"><Brand /></div>
        <div className="login-content">
          <Link to="/" className="text-action login-back"><Icon name="back" size={17} /> Back to overview</Link>
          <h1>Staff sign in</h1>
          <p className="login-description">Use your staff account to open the tax fetch console.</p>

          <form className="login-form" onSubmit={onSubmit}>
            {error && <div id="login-error"><Alert>{error}</Alert></div>}
            <label className="field" htmlFor="username">
              Username
              <input id="username" name="username" value={username} onChange={(e) => setUsername(e.target.value)}
                     autoComplete="username" autoCapitalize="none" spellCheck={false} required />
            </label>
            <div className="field">
              <label htmlFor="password">Password</label>
              <div className="password-field">
                <input id="password" name="password" type={showPassword ? 'text' : 'password'}
                       value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
                <button type="button" className="icon-btn" onClick={() => setShowPassword(!showPassword)}
                        aria-label={showPassword ? 'Hide password' : 'Show password'} title={showPassword ? 'Hide password' : 'Show password'}>
                  <Icon name={showPassword ? 'eyeOff' : 'eye'} size={19} />
                </button>
              </div>
            </div>
            <button type="submit" className="btn btn-primary login-submit" id="sign-in" disabled={busy}>
              {busy ? 'Signing in…' : 'Sign in'} <Icon name="arrow" size={18} />
            </button>
          </form>
        </div>
      </div>
      <div className="login-art" aria-hidden="true">
        <img src={documentImage} alt="" width="1327" height="1185" />
      </div>
    </main>
  )
}
