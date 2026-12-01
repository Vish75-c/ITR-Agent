import { useEffect } from 'react'
import { Navigate, Route, Routes, useNavigate } from 'react-router-dom'
import { useAuth } from './auth'
import Layout from './components/Layout'
import RequireAuth from './components/RequireAuth'
import LoginPan from './pages/LoginPan'
import LoginPassword from './pages/LoginPassword'
import LoginOtp from './pages/LoginOtp'
import Dashboard from './pages/Dashboard'
import Profile from './pages/Profile'
import FiledReturnsPage from './pages/FiledReturnsPage'
import AisPage from './pages/AisPage'
import { AccountLocked, NotFound, TooManyRequests } from './pages/StatusPages'

export default function App() {
  const navigate = useNavigate()
  const { setState } = useAuth()

  useEffect(() => {
    const onRateLimited = (e) => navigate('/too-many-requests', { state: e.detail })
    const onExpired = () => {
      setState({ stage: 'pan', expired: true })
      navigate('/login', { replace: true })
    }
    window.addEventListener('taxdesk:rate-limited', onRateLimited)
    window.addEventListener('taxdesk:session-expired', onExpired)
    return () => {
      window.removeEventListener('taxdesk:rate-limited', onRateLimited)
      window.removeEventListener('taxdesk:session-expired', onExpired)
    }
  }, [navigate, setState])

  return (
    <Layout>
      <Routes>
        <Route path="/" element={<Navigate to="/dashboard" replace />} />
        <Route path="/login" element={<LoginPan />} />
        <Route path="/login/password" element={<LoginPassword />} />
        <Route path="/login/otp" element={<LoginOtp />} />
        <Route path="/locked" element={<AccountLocked />} />
        <Route path="/too-many-requests" element={<TooManyRequests />} />
        <Route element={<RequireAuth />}>
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/profile" element={<Profile />} />
          <Route path="/ais" element={<AisPage />} />
          <Route path="/efile/income-tax-returns/filed" element={<FiledReturnsPage />} />
        </Route>
        <Route path="*" element={<NotFound />} />
      </Routes>
    </Layout>
  )
}
