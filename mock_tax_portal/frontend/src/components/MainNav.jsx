import { useEffect, useRef, useState } from 'react'
import { NavLink, useLocation } from 'react-router-dom'

// Top menu laid out like an e-filing portal:
// Dashboard | e-File ▾ (Income Tax Returns ▸ View Filed Returns) | AIS | Services | Profile
export default function MainNav() {
  const [open, setOpen] = useState(null) // null | 'efile' | 'efile-itr'
  const ref = useRef(null)
  const location = useLocation()

  useEffect(() => setOpen(null), [location.pathname])
  useEffect(() => {
    const close = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(null) }
    const esc = (e) => { if (e.key === 'Escape') setOpen(null) }
    document.addEventListener('click', close)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('click', close); document.removeEventListener('keydown', esc) }
  }, [])

  const efileOpen = open === 'efile' || open === 'efile-itr'
  const efileActive = location.pathname.startsWith('/efile')

  return (
    <nav className="mainnav" aria-label="Main menu" ref={ref}>
      <ul className="nav-list">
        <li><NavLink to="/dashboard" id="nav-dashboard">Dashboard</NavLink></li>

        <li className={`has-menu ${efileOpen ? 'open' : ''}`}
            onMouseEnter={() => setOpen((o) => o ?? 'efile')} onMouseLeave={() => setOpen(null)}>
          <button type="button" id="nav-efile" className={`nav-btn ${efileActive ? 'active' : ''}`}
                  aria-haspopup="true" aria-expanded={efileOpen}
                  onClick={() => setOpen(efileOpen ? null : 'efile')}>
            e-File <span aria-hidden="true">▾</span>
          </button>
          <ul className="submenu" role="menu" aria-labelledby="nav-efile">
            <li className={`has-menu ${open === 'efile-itr' ? 'open' : ''}`}
                onMouseEnter={() => setOpen('efile-itr')} onMouseLeave={() => setOpen('efile')}>
              <button type="button" id="nav-efile-itr" className="submenu-btn" role="menuitem"
                      aria-haspopup="true" aria-expanded={open === 'efile-itr'}
                      onClick={() => setOpen(open === 'efile-itr' ? 'efile' : 'efile-itr')}>
                Income Tax Returns <span aria-hidden="true">▸</span>
              </button>
              <ul className="submenu submenu-right" role="menu" aria-labelledby="nav-efile-itr">
                <li><span role="menuitem" className="disabled" aria-disabled="true">File Income Tax Return</span></li>
                <li><NavLink role="menuitem" id="nav-view-filed-returns" to="/efile/income-tax-returns/filed">View Filed Returns</NavLink></li>
              </ul>
            </li>
            <li><span role="menuitem" className="disabled" aria-disabled="true">e-Verify ITR</span></li>
          </ul>
        </li>

        <li><NavLink to="/ais" id="nav-ais">AIS</NavLink></li>
        <li><span className="disabled" aria-disabled="true">Services</span></li>
        <li><NavLink to="/profile" id="nav-profile">Profile</NavLink></li>
      </ul>
    </nav>
  )
}
