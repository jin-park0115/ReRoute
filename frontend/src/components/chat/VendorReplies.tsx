import type { DemoOutcome } from '../../services/api'
import { dayLabel, hhmm } from '../../services/tripView'
import type { Item } from '../../types/records'
import { VENDOR } from '../common/labels'
import { Badge } from '../common/ui'

const outcomes = [['confirmed', '픽업 확정'], ['declined', '변경 거절'], ['timeout', '마감까지 무응답']] as const

export function VendorReplies({ items, tz, busy, onReplay }: {
  items: Item[]
  tz: string
  busy: boolean
  onReplay: (id: string, outcome: DemoOutcome) => void
}) {
  return items.map((item) => {
    const { vendor_status: status, demo_request_id: id } = item
    if (item.type !== 'rental' || !status || status === 'not_requested' || item.status === 'cancelled') return null
    const waiting = status === 'waiting'
    const at = waiting ? item.reply_deadline : status === 'confirmed' ? item.pickup_at : null
    return (
      <section key={item.id} className="box space-y-2 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <strong>{item.name || '렌터카'}</strong>
          <Badge tone={VENDOR[status].tone}>{VENDOR[status].text}</Badge>
        </div>
        {at && <p>{waiting ? '회신 마감' : '확정 픽업'} · <time dateTime={at}>{dayLabel(at, tz).split(' · ')[0]} {hhmm(at, tz)}</time></p>}
        {id && waiting && (
          <>
            <p className="sub">체험용 여행이에요. 업체의 답을 골라 다음 상황을 볼 수 있어요. 실제 예약은 바뀌지 않아요.</p>
            <div className="flex flex-wrap gap-2">
              {outcomes.map(([key, label]) => (
                <button key={key} type="button" disabled={busy} onClick={() => onReplay(id, key)}
                  className="btn">{label}</button>
              ))}
            </div>
          </>
        )}
      </section>
    )
  })
}
