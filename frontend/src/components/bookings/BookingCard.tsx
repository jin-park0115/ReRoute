// 예약 확인 화면(#113)의 카드: 체크박스, 종류 아이콘, 제목, 한 줄 요약, 읽은 값·원문 인용 확인과 고치기
import { BedDouble, Bookmark, CalendarHeart, Car, ChevronRight, Plane, Ticket, type LucideIcon } from 'lucide-react'
import { useState } from 'react'
import type { BookingCard as Card, BookingKind } from '../../types/records'
import { Badge } from '../common/ui'

const ICON: Record<BookingKind, LucideIcon> = {
  flight: Plane, rental: Car, hotel: BedDouble, ticket: Ticket, event: CalendarHeart, other: Bookmark,
}
const LABEL: Record<string, string> = {
  title: '이름', flight: '편명', date: '날짜', time: '시각', deadline: '마감', reservation_id: '예약번호', location: '장소',
}

export function BookingCard({ card, checked, onCheck, edits, onEdit }: {
  card: Card
  checked: boolean
  onCheck: (on: boolean) => void
  edits: Record<string, string>
  onEdit: (field: string, value: string) => void
}) {
  const [open, setOpen] = useState(false)
  const Icon = ICON[card.kind]
  const edited = Object.keys(edits).length > 0
  const [badge, ...more] = card.reason?.split(' · ') ?? []
  return (
    <div className="border-b border-line py-3 last:border-0">
      <label className="flex min-h-11 cursor-pointer items-center gap-3">
        <input type="checkbox" className="size-5 flex-none accent-[var(--color-primary)]" checked={checked}
          onChange={(e) => onCheck(e.target.checked)} aria-label={`${card.title} 여행에 넣기`} />
        <span className="grid size-[42px] flex-none place-items-center rounded-[15px] bg-icon-bg text-icon">
          <Icon size={22} strokeWidth={1.8} aria-hidden />
        </span>
        <span className="min-w-0 flex-1">
          <b className="block">{edits.title ?? card.title}</b>
          <small className="mt-[3px] block text-[13px] text-sub tabular-nums">{card.summary}</small>
          {more.length > 0 && <small className="mt-[3px] block text-xs text-sub">{more.join(' · ')}</small>}
        </span>
        {badge ? <Badge>{badge}</Badge> : edited && <Badge tone="neutral">직접 고침</Badge>}
      </label>
      <button type="button" className="link ml-[86px] flex items-center gap-0.5 py-1" aria-expanded={open} onClick={() => setOpen(!open)}>
        읽어낸 정보 확인·수정 <ChevronRight size={16} className={`transition-transform duration-200 ${open ? 'rotate-90' : ''}`} aria-hidden />
      </button>
      {open && (
        <dl className="box fade-in mt-1 space-y-3">
          {Object.entries(card.values).map(([field, v]) => (
            <div key={field}>
              <dt className="text-xs font-bold text-sub">{LABEL[field] ?? field}</dt>
              <dd>
                <input value={edits[field] ?? v.value} onChange={(e) => onEdit(field, e.target.value)}
                  aria-label={`${LABEL[field] ?? field} 고치기`}
                  className="mt-1 min-h-11 w-full rounded-xl border border-field bg-white px-3 text-[15px]" />
                <blockquote className="mt-1.5 border-l-2 border-field pl-3 text-[13px] text-sub">원문 “{v.quote}”</blockquote>
              </dd>
            </div>
          ))}
          {card.dropped.length > 0 && (
            <p className="sub">원문에서 근거를 못 찾아 비운 값: {card.dropped.map((f) => LABEL[f] ?? f).join(', ')}</p>
          )}
          {card.revisions > 1 && <p className="sub">같은 예약 메일 {card.revisions}통 중 가장 최근 메일 기준이에요.</p>}
        </dl>
      )}
    </div>
  )
}
