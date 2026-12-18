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
          {id && <Badge tone="neutral">시연 기록</Badge>}
        </div>
        {at && <p>{waiting ? '회신 마감' : '확정 픽업'} · <time dateTime={at}>{dayLabel(at, tz).split(' · ')[0]} {hhmm(at, tz)}</time></p>}
        {id && waiting && (
          <>
            <p className="sub">재생할 결과를 고르면 시연 시각이 해당 시점까지 이동해요. 실제 예약은 바뀌지 않아요.</p>
            <div className="flex flex-wrap gap-2">
              {outcomes.map(([key, label]) => (
                <button key={key} type="button" disabled={busy} onClick={() => onReplay(id, key)}
                  className="min-h-11 rounded-xl border border-field px-3 disabled:opacity-45">{label}</button>
              ))}
            </div>
          </>
        )}
      </section>
    )
  })
}
