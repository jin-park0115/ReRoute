// 예약 확인 화면(#113)의 카드: 체크박스, 종류 아이콘, 제목, 한 줄 요약, 읽은 값·원문 인용 확인과 고치기
import { BedDouble, Bookmark, CalendarHeart, Car, ChevronDown, Plane, Ticket, type LucideIcon } from 'lucide-react'
import { useState } from 'react'
import type { BookingCard as Card, BookingKind } from '../../types/records'
import { itemKind, TINT } from '../common/labels'
import { Badge } from '../common/ui'

const ICON: Record<BookingKind, LucideIcon> = {
  flight: Plane, rental: Car, hotel: BedDouble, ticket: Ticket, event: CalendarHeart, other: Bookmark,
}
const KIND: Partial<Record<BookingKind, string>> = { flight: '항공', rental: '렌터카', hotel: '숙소' }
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
    <div className="border-b border-line pt-4 pb-1 last:border-0">
      <label className="flex min-h-11 cursor-pointer items-start gap-3">
        <input type="checkbox" className="mt-2 size-6 flex-none accent-[var(--color-primary)]" checked={checked}
          onChange={(e) => onCheck(e.target.checked)} aria-label={`${card.title} 여행에 넣기`} />
        <span className={`grid size-[42px] flex-none place-items-center rounded-[15px] ${TINT[KIND[card.kind] ?? itemKind('appointment', card.title).category] ?? 'bg-icon-bg text-icon'}`}>
          <Icon size={20} strokeWidth={1.8} aria-hidden />
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-baseline justify-between gap-x-2">
            <b className="text-base">{edits.title ?? card.title}</b>
            {badge ? <Badge>{badge}</Badge> : edited && <Badge tone="neutral">직접 고침</Badge>}
          </span>
          <span className="mt-0.5 block text-sm text-sub tabular-nums">{card.summary}</span>
          {more.length > 0 && <span className="mt-0.5 block text-[13px] text-sub">{more.join(' · ')}</span>}
        </span>
      </label>
      <button type="button" className="link ml-[90px] flex items-center gap-0.5 text-sub" aria-expanded={open} onClick={() => setOpen(!open)}>
        내용 확인·수정 <ChevronDown size={16} className={`transition-transform duration-200 ${open ? 'rotate-180' : ''}`} aria-hidden />
      </button>
      {open && (
        <div className="fade-in mt-1 mb-4 space-y-4 rounded-[20px] bg-surface p-[18px]">
          {Object.entries(card.values).map(([field, v]) => (
            <label key={field} className="block text-sm font-semibold">{LABEL[field] ?? field}
              <input value={edits[field] ?? v.value} onChange={(e) => onEdit(field, e.target.value)} className="field mt-1.5" />
              <span className="mt-1.5 block text-[13px] font-normal text-sub">메일 내용 “{v.quote}”</span>
            </label>
          ))}
          {card.dropped.length > 0 && (
            <p className="sub">메일에서 찾지 못했어요: {card.dropped.map((f) => LABEL[f] ?? f).join(', ')}</p>
          )}
          {card.revisions > 1 && <p className="sub">같은 예약 메일 {card.revisions}통 중 가장 최근 내용이에요.</p>}
        </div>
      )}
    </div>
  )
}
