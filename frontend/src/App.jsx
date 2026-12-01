import { Navigate, Outlet, Route, Routes, useLocation } from 'react-router-dom'
import { useAuth } from './auth'
import Layout from './components/Layout'
import { Loading } from './components/ui'
import LandingPage from './pages/LandingPage'
import LoginPage from './pages/LoginPage'
import CustomersPage from './features/tax_fetch/CustomersPage'
import CustomerPage from './features/tax_fetch/CustomerPage'
import RunPage from './features/tax_fetch/RunPage'
import RunsPage from './features/tax_fetch/RunsPage'
import NeedsYouPage from './features/tax_fetch/NeedsYouPage'
import AuditPage from './features/tax_fetch/AuditPage'

function StaffRoutes() {
  const { user } = useAuth()
  const { pathname, search } = useLocation()
  if (!user) return <Navigate to="/login" state={{ returnTo: pathname + search }} replace />
  return <Layout><Outlet /></Layout>
}

export default function App() {
  const { user } = useAuth()
  const { state } = useLocation()
  const returnTo = state?.returnTo ?? '/customers'

  if (user === undefined) {
    return <main className="session-loading"><Loading>Opening workspace…</Loading></main>
  }
  return (
    <Routes>
      <Route path="/" element={user ? <Navigate to="/customers" replace /> : <LandingPage />} />
      <Route path="/login" element={user ? <Navigate to={returnTo} replace /> : <LoginPage />} />
      <Route element={<StaffRoutes />}>
        <Route path="/customers" element={<CustomersPage />} />
        <Route path="/customers/:id" element={<CustomerPage />} />
        <Route path="/runs" element={<RunsPage />} />
        <Route path="/runs/:id" element={<RunPage />} />
        <Route path="/needs-you" element={<NeedsYouPage />} />
        <Route path="/audit" element={<AuditPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}
