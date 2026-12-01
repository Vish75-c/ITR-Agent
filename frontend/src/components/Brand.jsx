import { Link } from 'react-router-dom'
import mark from '../assets/prosperr-mark.png'

export default function Brand({ to = '/', workspace = false }) {
  return (
    <Link to={to} className="brand">
      <img className="brand-mark" src={mark} width="34" height="34" alt="" />
      <span>
        <span className="brand-name">Prosperr<span>.io</span></span>
        {workspace && <span className="brand-sub">Tax fetch console</span>}
      </span>
    </Link>
  )
}
