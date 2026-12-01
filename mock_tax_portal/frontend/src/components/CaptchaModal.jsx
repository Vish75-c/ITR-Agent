import { useCallback, useEffect, useRef, useState } from 'react'

// CAPTCHA popup: image, text box, refresh, Cancel / Proceed.
// `load()` returns a fresh challenge { captcha_id, image_url }.
// `submit(captchaId, answer)` resolves on success or throws an ApiError.
export default function CaptchaModal({ title, load, submit, onClose }) {
  const [challenge, setChallenge] = useState(null)
  const [answer, setAnswer] = useState('')
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const inputRef = useRef(null)

  const refresh = useCallback(async (keepError = false) => {
    if (!keepError) setError(null)
    setAnswer('')
    setChallenge(null)
    try {
      setChallenge(await load())
    } catch (err) {
      setError(err.message)
    }
    inputRef.current?.focus()
  }, [load])

  useEffect(() => { refresh() }, [refresh])
  useEffect(() => {
    const esc = (e) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', esc)
    return () => document.removeEventListener('keydown', esc)
  }, [onClose])

  async function onSubmit(e) {
    e.preventDefault()
    if (!challenge) return
    setBusy(true)
    try {
      await submit(challenge.captcha_id, answer.trim())
    } catch (err) {
      setError(err.message)
      await refresh(true) // every challenge is single use
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="modal-backdrop" id="captcha-modal" role="dialog" aria-modal="true" aria-labelledby="captcha-title">
      <form className="modal captcha" onSubmit={onSubmit}>
        <h2 id="captcha-title">{title}</h2>
        <p className="muted">Enter the characters shown in the image to continue.</p>
        <div className="captcha-row">
          <div className="captcha-image">
            {challenge
              ? <img id="captcha-image" src={challenge.image_url} alt="CAPTCHA image: type the characters shown" width="220" height="70" />
              : <span className="muted">Loading…</span>}
          </div>
          <button type="button" className="btn btn-sm" id="captcha-refresh" onClick={() => refresh()} disabled={busy}
                  aria-label="Get a new CAPTCHA image">↻ Refresh</button>
        </div>
        <label htmlFor="captcha-input">CAPTCHA</label>
        <input id="captcha-input" ref={inputRef} type="text" value={answer} maxLength={6} autoComplete="off"
               autoCapitalize="characters" spellCheck={false} autoFocus required
               onChange={(e) => setAnswer(e.target.value.toUpperCase())} />
        {error && <div className="alert alert-error" id="captcha-error" role="alert">{error}</div>}
        <div className="modal-actions">
          <button type="button" className="btn" id="captcha-cancel" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" id="captcha-proceed" disabled={busy || !challenge || !answer.trim()}>Proceed</button>
        </div>
      </form>
    </div>
  )
}
