import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '../auth'
import MainNav from './MainNav'

export default function Layout({ children }) {
  const { state, logout } = useAuth()
  const navigate = useNavigate()
  const user = state.stage === 'authenticated' ? state.user : null

  async function onLogout() {
    await logout()
    navigate('/login', { replace: true, state: { message: 'You have been logged out.' } })
  }

  return (
    <>
      <div className="mock-banner" role="note">
        TaxDesk (mock) is a practice portal for a college project. It is not a government website and holds no real data.
      </div>
      <header className="topbar">
        <div className="topbar-inner">
          <Link className="brand" to={user ? '/dashboard' : '/login'}>
            <span className="brand-mark" aria-hidden="true">TD</span>
            <span className="brand-name">TaxDesk <small>(mock)</small></span>
          </Link>
          {user && (
            <div className="topbar-user">
              <span className="user-name" id="header-user-name">{user.name}</span>
              <span className="user-pan">{user.masked_pan}</span>
              <button type="button" className="btn btn-ghost btn-sm" id="logout-button" onClick={onLogout}>Logout</button>
            </div>
          )}
        </div>
      </header>
      {user && <MainNav />}
      <main className="container">{children}</main>
      <footer className="footer">TaxDesk (mock) · fictional data only · localhost</footer>
    </>
  )
}
