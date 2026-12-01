import { useEffect } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useAuth, usePageId } from '../auth'

export function AccountLocked() {
  usePageId('account-locked')
  const { state } = useLocation()
  const { refresh } = useAuth()
  useEffect(() => { refresh() }, [refresh])
  return (
    <section className="panel narrow" id="account-locked">
      <h1>Account locked</h1>
      <p>{state?.message ?? 'Too many incorrect password attempts. The account is locked for security.'}</p>
      <p className="muted">In this mock the lock clears after <code>LOCKOUT_MINUTES</code> or when the API restarts.</p>
      <Link className="btn" to="/login">Back to login</Link>
    </section>
  )
}

export function TooManyRequests() {
  usePageId('too-many-requests')
  const { state } = useLocation()
  return (
    <section className="panel narrow" id="too-many-requests">
      <h1>Too many requests</h1>
      <p>You are sending requests too quickly. Please wait {state?.retry_after ?? 10} seconds and try again.</p>
      <Link className="btn" to="/dashboard">Try again</Link>
    </section>
  )
}

export function NotFound() {
  usePageId('not-found')
  return (
    <section className="panel narrow">
      <h1>404</h1>
      <p>Page not found.</p>
      <Link className="btn" to="/">Go home</Link>
    </section>
  )
}
