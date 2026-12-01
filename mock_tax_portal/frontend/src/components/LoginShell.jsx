const STEPS = ['PAN', 'Password', 'OTP']

export default function LoginShell({ step, showOtp = false, error, notice, children }) {
  const steps = showOtp ? STEPS : STEPS.slice(0, 2)
  return (
    <div className="login-wrap">
      <section className="login-card">
        <ol className="steps" aria-label="Login steps">
          {steps.map((label, i) => (
            <li key={label} className={i + 1 < step ? 'done' : i + 1 === step ? 'current' : ''}>{label}</li>
          ))}
        </ol>
        {notice && <div className="alert alert-warning" role="status">{notice}</div>}
        {error && <div className="alert alert-error" id="login-error" role="alert">{error}</div>}
        {children}
      </section>
      <aside className="login-aside">
        <h2>Test accounts</h2>
        <p>Any PAN from <code>backend/data/taxpayers.json</code>, password <code>Test@1234</code>.</p>
        <p><code>CDEPK9012M</code> also asks for OTP <code>123456</code>. <code>BCDPM5678L</code> and <code>DEFPN3456N</code> see a notice popup.</p>
      </aside>
    </div>
  )
}
