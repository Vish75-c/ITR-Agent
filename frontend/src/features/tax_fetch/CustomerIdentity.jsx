import { Link } from 'react-router-dom'
import Icon from '../../components/Icon'
import { host } from '../../format'

export function customerInitials(name, pan) {
  return name ? name.trim().split(/\s+/).slice(0, 2).map((word) => word[0]).join('').toUpperCase() : pan.slice(0, 2)
}

export function customerStatus(customer) {
  if (!customer.has_consent) return 'no-consent'
  if (customer.login_blocked) return 'blocked'
  if (customer.active_run) return 'running'
  return 'ready'
}

export function CustomerState({ customer }) {
  switch (customerStatus(customer)) {
    case 'no-consent': return <span className="badge badge-bad">No consent</span>
    case 'blocked': return <span className="badge badge-bad" title={customer.login_blocked_reason}>Login blocked</span>
    case 'running': return (
      <Link to={'/runs/' + customer.active_run} className="badge badge-info">
        In progress <Icon name="chevron" size={13} />
      </Link>
    )
    default: return <span className="badge badge-good">Ready</span>
  }
}

export function PortalLink({ customer }) {
  return (
    <a href={customer.portal_url} target="_blank" rel="noreferrer" className="portal-link" title={customer.portal_url}>
      {host(customer.portal_url)} <Icon name="external" size={15} />
    </a>
  )
}
