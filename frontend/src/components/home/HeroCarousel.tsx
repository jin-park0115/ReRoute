// 홈 여행지 그림 카드를 캐러셀로: 열린 알림마다 한 장씩, 알림이 없으면 가장 가까운 다음 일정 한 장
import { CircleHelp, Siren, type LucideIcon } from 'lucide-react'
import { useRef, useState } from 'react'
import { itemLabel, type AlertKind, type HomeAlert } from '../../services/alerts'
import { hhmm, when, type TripView } from '../../services/tripView'
import type { Item } from '../../types/records'
import type { Page } from '../common/ui'
import { FlightHeroBody, HeroFrame } from '../flight/FlightHero'

/** 알림 종류별 위험 표시. 위험·미확정은 빨강, 질문은 초록(기다리는 중) */
const LOOK: Record<AlertKind, { icon: LucideIcon; tag: string; pill: string }> = {
  risk: { icon: Siren, tag: '일정 변경', pill: 'bg-warn' },
  unresolved: { icon: Siren, tag: '아직 확정 전', pill: 'bg-warn' },
  question: { icon: CircleHelp, tag: '답이 필요해요', pill: 'bg-primary' },
}
const CTA: Record<HomeAlert['cta'], string | null> = {
  alternatives: '이동 방법 보기', messages: '문구 보기', chat: '루티에게 묻기', home: null,
}

/** 크게 보일 한 줄: 무엇이 얼마나 위험한지 */
function headline(a: HomeAlert) {
  const n = a.item_ids.length
  if (a.kind === 'question') return '하나만 알려 주세요'
  if (a.kind === 'unresolved') return '업체가 아직 바꾸지 못했어요'
  return a.proposal_id ? `일정 ${n}건에 늦을 수 있어요` : `일정 ${n}건을 조정해 주세요`
}

/** 그림 위 아래쪽 흰 띠: 영향받는 일정과 다음 행동 */
function AlertBar({ a, go }: { a: HomeAlert; go: (p: Page) => void }) {
  const cta = CTA[a.cta]
  return (
    <div className="flex min-h-[52px] items-center gap-2.5 rounded-2xl bg-white/92 py-2 pr-2 pl-3.5 text-ink shadow-sm backdrop-blur">
      <small className="line-clamp-2 min-w-0 flex-1 text-[13px] leading-[1.35] font-medium text-sub">
        {a.item_names || (a.kind === 'question' ? '아래 질문에 답해 주세요' : a.title)}
      </small>
      {cta && (
        <button type="button" onClick={() => go(a.cta as Page)}
          className="min-h-11 flex-none rounded-xl bg-warn px-3.5 text-sm font-bold text-white">{cta}</button>
      )}
    </div>
  )
}

/** 알림 한 장: 위험 표시 → 큰 한 줄 → 무엇이 바뀌었는지, 아래 흰 띠에 영향받는 일정과 다음 행동 */
function Slide({ a, v, go }: { a: HomeAlert; v: TripView; go: (p: Page) => void }) {
  const f = v.flight
  const { icon: Icon, tag, pill } = LOOK[a.kind]
  return (
    <HeroFrame code={f?.location} at={v.arrival ?? f?.arrive ?? a.opened_at} tz={v.tz} footer={<AlertBar a={a} go={go} />}>
      <span className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[13px] font-bold text-white ${pill}`}>
        <Icon size={13} strokeWidth={2.4} aria-hidden /> {tag}
      </span>
      <b className="mt-1.5 block text-[24px] leading-[1.25] font-bold tracking-[-0.8px] [text-shadow:0_1px_8px_rgb(0_0_0/0.25)]">{headline(a)}</b>
      <p className="mt-0.5 truncate text-[13px] font-semibold [text-shadow:0_1px_6px_rgb(0_0_0/0.45)]">{a.detail}</p>
    </HeroFrame>
  )
}

function NextSlide({ next, v, base }: { next?: { item: Item; at: string }; v: TripView; base: string }) {
  const f = next?.item.type === 'flight' ? next.item : v.flight // 왕복이면 다음에 탈 편
  if (!next || next.item.type === 'flight') {
    const arrival = f && (v.arrivals[f.id] ?? f.arrive)
    return f?.arrive && arrival ? <HeroFrame code={f.location} at={arrival} tz={v.tz}><FlightHeroBody v={{ ...v, flight: f, arrival }} /></HeroFrame> : null
  }
  const time = hhmm(next.at, v.tz)
  const day = when(next.at, v.tz, base).slice(0, -time.length).trim() // 같은 날이면 빈 글자
  return (
    <HeroFrame code={f?.location} at={next.at} tz={v.tz}>
      <span className="text-sm font-bold">다음 일정{day && ` · ${day}`}</span>
      <div className="my-1.5 text-[36px] leading-tight font-bold tracking-[-1.6px] tabular-nums">{time}</div>
      <b className="block truncate text-[17px]">{itemLabel(next.item)}</b>
      {next.item.location && <small className="mt-0.5 block truncate text-[13px] font-medium">{next.item.location}</small>}
    </HeroFrame>
  )
}

export function HeroCarousel({ alerts, next, v, base, go, status }: {
  status?: string
  alerts: HomeAlert[]; next?: { item: Item; at: string }; v: TripView; base: string; go: (p: Page) => void
}) {
  const track = useRef<HTMLDivElement>(null)
  const [index, setIndex] = useState(0)
  const drag = useRef<{ x: number; left: number; start: number } | null>(null)
  const [dragging, setDragging] = useState(false)
  // 알림 카드가 앞에, 맨 뒤는 늘 지금 일정(항공편 도착 또는 가장 가까운 다음 일정)
  const cancelled = status?.endsWith('결항')
  const unclear = status?.endsWith('확인 필요')
  const slides = [
    ...alerts.map((a) => ({ key: a.id, label: a.title, body: <Slide a={a} v={v} go={go} /> })),
    { key: 'next', label: '다음 일정', body: status && v.flight
      ? <HeroFrame code={v.flight.location} at={v.flight.arrive ?? base} tz={v.tz}>
        {cancelled || !v.flight.arrive ? <><b className="block text-sm">{v.flight.flight}</b><b className="mt-1.5 block text-[32px] leading-tight">{cancelled ? '결항됐어요' : status}</b></>
          : <FlightHeroBody v={{ ...v, arrival: v.flight.arrive }} note={unclear ? '예약 시각이에요 · 변경 내용 확인 필요' : '예약 시각이에요'} />}
      </HeroFrame>
      : <NextSlide next={next} v={v} base={base} /> },
  ]
  const GAP = 12 // gap-3
  const show = (k: number) => track.current?.scrollTo({ left: k * (track.current.clientWidth + GAP), behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
  return (
    <section className="mt-5" aria-roledescription="캐러셀" aria-label={alerts.length ? `알림 ${alerts.length}건` : '다음 일정'}>
      {/* 터치는 브라우저가 밀어 넘기고, 마우스는 끌어서 넘긴다. 끄는 동안은 자석 맞춤을 꺼 둔다 */}
      <div ref={track} className={`flex gap-3 overflow-x-auto select-none [scrollbar-width:none] ${dragging ? 'cursor-grabbing' : 'snap-x snap-mandatory cursor-grab'}`}
        onPointerDown={(e) => {
          if (e.pointerType !== 'mouse' || slides.length < 2) return
          drag.current = { x: e.clientX, left: e.currentTarget.scrollLeft, start: index }
        }}
        onPointerMove={(e) => {
          if (!drag.current) return
          const dx = e.clientX - drag.current.x
          if (!dragging && Math.abs(dx) < 5) return
          if (!dragging) { setDragging(true); e.currentTarget.setPointerCapture(e.pointerId) }
          e.currentTarget.scrollLeft = drag.current.left - dx
        }}
        onPointerUp={(e) => {
          if (!drag.current) return
          const moved = e.clientX - drag.current.x
          const start = drag.current.start
          drag.current = null
          if (!dragging) return
          setDragging(false)
          // 1/5 넘게 끌면 그쪽 카드로
          const w = e.currentTarget.clientWidth
          show(Math.max(0, Math.min(slides.length - 1, start + (moved < -w / 5 ? 1 : moved > w / 5 ? -1 : 0))))
        }}
        onClickCapture={(e) => { if (dragging) e.stopPropagation() }}
        onScroll={(e) => setIndex(Math.round(e.currentTarget.scrollLeft / (e.currentTarget.clientWidth + GAP)))}>
        {slides.map((s, k) => (
          <div key={s.key} className="w-full flex-none snap-center" aria-roledescription="슬라이드" aria-label={`${k + 1}/${slides.length} ${s.label}`}>
            {s.body}
          </div>
        ))}
      </div>
      {slides.length > 1 && (
        <div className="mt-1 flex justify-center">
          {slides.map((s, k) => (
            <button key={s.key} type="button" aria-label={`${k + 1}번째 카드: ${s.label}`} aria-current={k === index} onClick={() => show(k)}
              className="grid min-h-8 min-w-6 place-items-center">
              <span className={`block h-1.5 rounded-full transition-all ${k === index ? 'w-4 bg-warn' : 'w-1.5 bg-input'}`} />
            </button>
          ))}
        </div>
      )}
    </section>
  )
}
