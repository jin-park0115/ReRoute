import type { ServerTrip } from '../../types/records'

export function VendorReplies({ replies }: { replies?: ServerTrip['vendor_replies'] }) {
  if (!replies?.length) return null
  return <section aria-label="업체 회신" className="box my-2 text-sm">
    <b>Gmail · 예약 업체 회신</b>
    {replies.map(row => <div className="mt-3" key={row.item_id}>
      <strong>{row.name}</strong> <span className="sub">최근 회신 {row.received}</span>
      {row.messages.map(line => <p key={line} className="mt-1">{line}</p>)}
    </div>)}
    <p className="mt-3 text-muted">회신을 확인해도 앱 일정과 실제 예약은 그대로예요.</p>
  </section>
}
