import { api } from '../../api'
import { Alert, Empty, LoadError, Loading, PageHeader } from '../../components/ui'
import { usePoll } from '../../hooks'
import HumanRequestCard from './HumanRequestCard'

export default function NeedsYouPage() {
  const { data: requests, error, refresh } = usePoll(api.needsYou, { interval: 1500 })

  return (
    <>
      <PageHeader title="Needs you" actions={requests?.length > 0 && <span className="badge badge-warn">{requests.length} waiting</span>}>
        <p>Respond to CAPTCHA and OTP requests to continue a paused fetch.</p>
      </PageHeader>
      {requests ? (
        <>
          <Alert>{error?.message}</Alert>
          {requests.length ? (
            <div className="stack">{requests.map((request) => <HumanRequestCard key={request.id} request={request} onAnswered={refresh} />)}</div>
          ) : (
            <section className="card">
              <Empty icon="inbox" title="No requests waiting">Verification requests will appear here when a run needs your help.</Empty>
            </section>
          )}
        </>
      ) : error ? <LoadError error={error} onRetry={refresh} /> : <Loading>Checking for requests…</Loading>}
    </>
  )
}
