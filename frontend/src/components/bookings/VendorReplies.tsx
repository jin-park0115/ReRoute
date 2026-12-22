import type { ServerTrip } from '../../types/records'

export function VendorReplies({ replies }: { replies?: ServerTrip['vendor_replies'] }) {
  if (!replies?.length) return null
  return <section aria-label="업체 회신" className="box text-sm">
    <b className="text-base">예약 업체에서 답이 왔어요</b>
    {replies.map(row => <div className="mt-3" key={row.item_id}>
      <p className="flex flex-wrap items-baseline justify-between gap-x-2"><strong>{row.name}</strong> <span className="text-[13px] text-sub">최근 회신 {row.received}</span></p>
      {row.messages.map(line => <p key={line} className="mt-0.5">{line}</p>)}
    </div>)}
    <p className="sub mt-3">내 일정과 실제 예약은 그대로예요.</p>
  </section>
}
