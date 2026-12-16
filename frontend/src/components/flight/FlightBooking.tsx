import { Check, Copy, ExternalLink, Plane } from 'lucide-react'
import { useState } from 'react'
import type { FlightBookingCard } from '../../types/records'
import { dayKey, hhmm, won } from '../../services/tripView'
import { airport } from '../common/labels'
import { Badge } from '../common/ui'

/** 비교 화면과 승인 후 일정표에서 같은 기록을 표시한다. */
export function FlightBooking({ card: c, tz }: { card: FlightBookingCard; tz: string }) {
  const [copied, setCopied] = useState<'done' | 'failed' | null>(null)
  const date = dayKey(c.depart, tz)
  const arrival = dayKey(c.airport_arrive, tz)
  const bag = c.checked_bag == null ? '확인 필요' : c.checked_bag ? '있음' : '없음'
  const seat = c.seat_preference || '확인 필요'
  const from = `${airport(c.origin)}(${c.origin}) ${hhmm(c.depart, tz)}`
  const to = `${airport(c.destination)}(${c.destination}) ${arrival === date ? '' : arrival + ' '}${hhmm(c.airport_arrive, tz)}`
  const details = [
    `${c.demo ? '[예시] ' : ''}${c.airline} ${c.flight} · ${date}`, `${from} → ${to}`,
    `${c.passengers}명 · 위탁 수하물 ${bag} · 희망 좌석 ${seat}`,
    `예상 변경 비용 ${won(c.extra_cost)} · 지상 이동비 별도`, '좌석 배정과 수하물 허용량은 항공사 확인 필요',
  ].join('\n')
  async function copy() {
    try {
      await navigator.clipboard.writeText(details)
      setCopied('done')
    } catch {
      setCopied('failed')
    }
  }
  const search = c.search?.url === 'https://www.koreanair.com/contents/booking/book-and-manage' ? c.search : null
  return (
    <section aria-label="예약 준비 카드" className="mt-4 overflow-hidden rounded-[18px] border border-field bg-white">
      <div className="flex items-center justify-between bg-surface px-4 py-3">
        <h2 className="m-0 text-base">예약 준비 카드</h2>
        {c.demo && <Badge tone="neutral">예시 항공편</Badge>}
      </div>
      <div className="px-4 pt-4 pb-3">
        <div className="flex flex-wrap justify-between gap-x-2 text-sm text-sub tabular-nums">
          <span>{c.airline} · <b className="text-ink">{c.flight}</b></span><span>{date}</span>
        </div>
        <div className="my-3 flex items-center gap-3 tabular-nums">
          <div><span className="text-sm">{airport(c.origin)} · {c.origin}</span>
            <strong className="block text-2xl">{hhmm(c.depart, tz)}</strong></div>
          <span className="flex flex-1 items-center gap-2 text-chosen" aria-hidden>
            <span className="flex-1 border-t border-dashed border-field" /><Plane size={19} className="rotate-45" />
            <span className="flex-1 border-t border-dashed border-field" />
          </span>
          <div className="text-right"><span className="text-sm">{airport(c.destination)} · {c.destination}</span>
            {arrival !== date && <small className="block">{arrival}</small>}
            <strong className="block text-2xl">{hhmm(c.airport_arrive, tz)}</strong></div>
        </div>
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 border-t border-dashed border-field pt-3 text-sm [&_dd]:text-right [&_dd]:font-semibold [&_dt]:text-sub">
          <dt>탑승 인원</dt><dd>{c.passengers}명 · 잔여 {c.seats_left}석</dd>
          <dt>위탁 수하물</dt><dd>{bag}</dd>
          <dt>희망 좌석</dt><dd className="break-all">{seat}</dd>
          <dt>예상 변경 비용</dt><dd className="text-primary">{won(c.extra_cost)} · 이동비 별도</dd>
        </dl>
        <p className="sub mt-3">좌석 배정과 수하물 허용량은 항공사에서 확인해 주세요.
          {c.demo && ' 예시 편명은 실제 예약과 연결되지 않아요.'}</p>
        <div className="mt-3 flex flex-wrap gap-2 text-sm">
          <button type="button" onClick={copy} className="flex min-h-11 grow items-center justify-center gap-1.5 rounded-xl bg-chip px-3 text-icon">
            {copied === 'done' ? <Check size={16} aria-hidden /> : <Copy size={16} aria-hidden />}
            <span aria-live="polite">{copied === 'done' ? '복사 완료' : '조건 복사'}</span>
          </button>
          {search && <a href={search.url} target="_blank" rel="noopener noreferrer" className="flex min-h-11 grow items-center justify-center gap-1.5 rounded-xl bg-primary px-3 font-bold text-white">
            {search.name}에서 검색 <ExternalLink size={15} aria-hidden />
          </a>}
        </div>
        {copied === 'failed' && <label className="sub block">아래 조건을 직접 복사해 주세요.
          <textarea readOnly value={details} className="mt-1 w-full rounded-lg border border-field p-2" rows={6} onFocus={e => e.currentTarget.select()} />
        </label>}
      </div>
    </section>
  )
}
