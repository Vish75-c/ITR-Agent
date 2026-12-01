import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import { api } from './api'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser] = useState(undefined)

  useEffect(() => {
    let active = true
    api.session()
      .then((session) => { if (active) setUser(session.user) })
      .catch(() => { if (active) setUser(null) })

    const onSignedOut = () => setUser(null)
    window.addEventListener('itr:signed-out', onSignedOut)
    return () => {
      active = false
      window.removeEventListener('itr:signed-out', onSignedOut)
    }
  }, [])

  const login = useCallback(async (username, password) => {
    await api.session() // Refresh the CSRF cookie even if the initial session check failed.
    setUser((await api.login(username, password)).user)
  }, [])

  return <AuthContext.Provider value={{ user, login }}>{children}</AuthContext.Provider>
}

export const useAuth = () => useContext(AuthContext)
