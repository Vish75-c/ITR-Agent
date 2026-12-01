import { useEffect, useRef } from 'react'

// The "surprise" popup some users get after login. It blocks the page until
// dismissed, so the agent has an unexpected screen to deal with.
export default function NoticeModal({ onReview, onLater }) {
  const laterRef = useRef(null)
  useEffect(() => { laterRef.current?.focus() }, [])
  return (
    <div className="modal-backdrop" id="notice-modal" role="dialog" aria-modal="true" aria-labelledby="notice-title">
      <div className="modal">
        <h2 id="notice-title">Important: update your contact details</h2>
        <p>Please make sure your registered email and mobile number are current. Notices and refunds are sent only to verified contact details.</p>
        <p className="muted">You can review your details under Profile at any time.</p>
        <div className="modal-actions">
          <button type="button" className="btn" id="notice-review" onClick={onReview}>Review details</button>
          <button type="button" className="btn btn-primary" id="notice-later" ref={laterRef} onClick={onLater}>Remind me later</button>
        </div>
      </div>
    </div>
  )
}
