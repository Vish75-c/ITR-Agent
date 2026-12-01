import { useEffect, useState } from 'react'
import { api } from '../api'
import { usePageId } from '../auth'

export default function Profile() {
  usePageId('profile')
  const [me, setMe] = useState(null)
  useEffect(() => { api.me().then(setMe).catch(() => {}) }, [])
  if (!me) return <p className="muted">Loading…</p>
  const rows = [
    ['Name', me.name], ['PAN', me.pan], ['Date of birth', me.dob], ['Email', me.email],
    ['Mobile', me.masked_mobile], ['Login OTP', me.otp_enabled ? 'On' : 'Off'],
  ]
  return (
    <section className="panel">
      <h1>My profile</h1>
      <dl className="kv">{rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
    </section>
  )
}
