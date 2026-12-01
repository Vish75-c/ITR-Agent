import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '../auth'

export default function RequireAuth() {
  const { state } = useAuth()
  const location = useLocation()
  if (state.stage === 'loading') return <p className="muted" data-loading>Loading…</p>
  if (state.stage !== 'authenticated') return <Navigate to="/login" replace state={{ from: location.pathname }} />
  return <Outlet />
}
