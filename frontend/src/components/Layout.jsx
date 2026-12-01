import { useEffect, useRef, useState } from 'react'
import { NavLink, useLocation } from 'react-router-dom'
import { api } from '../api'
import { useAuth } from '../auth'
import { usePoll } from '../hooks'
import Brand from './Brand'
import Icon from './Icon'
import { Alert } from './ui'

const navigation = [
  ['/customers', 'users', 'Tax customers'],
  ['/runs', 'activity', 'Runs'],
  ['/needs-you', 'inbox', 'Needs you'],
  ['/audit', 'history', 'Audit log'],
]

export default function Layout({ children }) {
  const { user } = useAuth()
  const { pathname } = useLocation()
  const { data: waiting } = usePoll(api.needsYou, { interval: 3000 })
  const count = waiting?.length ?? 0
  const [open, setOpen] = useState(false)
  const [signingOut, setSigningOut] = useState(false)
  const [error, setError] = useState(null)
  const toggle = useRef(null)
  const main = useRef(null)
  const previousPath = useRef(pathname)

  useEffect(() => {
    setOpen(false)
    window.scrollTo(0, 0)
    if (previousPath.current !== pathname) {
      main.current?.focus({ preventScroll: true })
      previousPath.current = pathname
    }
  }, [pathname])

  function onKeyDown(event) {
    if (event.key === 'Escape' && open) {
      setOpen(false)
      toggle.current?.focus()
    }
  }

  async function signOut() {
    setSigningOut(true)
    setError(null)
    try {
      await api.logout()
      window.location.replace('/')
    } catch (err) {
      setError(err.message)
      setSigningOut(false)
    }
  }

  return (
    <div className="shell" onKeyDown={onKeyDown}>
      <a className="skip-link" href="#workspace-main">Skip to content</a>
      <header className="mobile-bar">
        <Brand to="/customers" />
        <div className="button-row">
          {count > 0 && (
            <NavLink to="/needs-you" className="mobile-inbox" aria-label={'Needs you, ' + count + ' waiting'}>
              <Icon name="inbox" size={18} /><span className="count">{count}</span>
            </NavLink>
          )}
          <button ref={toggle} type="button" className="icon-btn" aria-label={open ? 'Close menu' : 'Open menu'}
                  aria-expanded={open} aria-controls="workspace-nav" onClick={() => setOpen(!open)}>
            <Icon name={open ? 'close' : 'menu'} />
          </button>
        </div>
      </header>

      <aside className="sidebar" id="workspace-nav" data-open={open}>
        <div className="sidebar-brand"><Brand to="/customers" workspace /></div>
        <nav className="sidebar-nav" aria-label="Workspace">
          {navigation.map(([to, icon, label]) => (
            <NavLink key={to} to={to} onClick={() => setOpen(false)} id={to === '/needs-you' ? 'nav-needs-you' : undefined}>
              <Icon name={icon} size={19} />
              <span>{label}</span>
              {to === '/needs-you' && count > 0 && <span className="count" aria-label={count + ' waiting'}>{count}</span>}
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-foot">
          <span className="avatar" aria-hidden="true">{(user.username[0] || 'S').toUpperCase()}</span>
          <div className="sidebar-user"><strong>{user.username}</strong><span>{user.is_staff ? 'Staff' : 'Signed in'}</span></div>
          <button type="button" className="icon-btn" onClick={signOut} title="Sign out" aria-label="Sign out" disabled={signingOut}>
            <Icon name="signout" size={18} />
          </button>
        </div>
      </aside>

      <main ref={main} className="main" id="workspace-main" tabIndex={-1}>
        <Alert>{error}</Alert>
        <div key={pathname} className="page-content">{children}</div>
      </main>
    </div>
  )
}
