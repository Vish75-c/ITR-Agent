import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import { api } from './api'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  // state.stage: 'loading' | 'pan' | 'password' | 'otp' | 'authenticated'
  const [state, setState] = useState({ stage: 'loading' })

  const refresh = useCallback(async () => {
    try {
      setState(await api.authState())
    } catch {
      setState({ stage: 'pan' })
    }
  }, [])

  useEffect(() => { refresh() }, [refresh])

  const logout = useCallback(async () => {
    try { await api.logout() } finally { setState({ stage: 'pan' }) }
  }, [])

  return <AuthContext.Provider value={{ state, setState, refresh, logout }}>{children}</AuthContext.Provider>
}

export const useAuth = () => useContext(AuthContext)

// Marks the current screen on <body data-page="..."> so the agent (and tests)
// can tell which page it is on without guessing from text.
export function usePageId(id) {
  useEffect(() => {
    document.body.dataset.page = id
    return () => { if (document.body.dataset.page === id) delete document.body.dataset.page }
  }, [id])
}
