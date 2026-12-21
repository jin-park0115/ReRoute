// 목업의 공통 조각: 머리말, 일정 줄, 배지, 하단 고정 영역, 알림, 상태 화면
import { CalendarDays, CornerUpRight, Headset, House, Inbox, LoaderCircle, Menu, RefreshCw, SlidersHorizontal, Ticket, type LucideIcon } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import type { Replay } from '../../hooks/useReplay'
import type { Trip, TripView } from '../../services/tripView'
import type { Citation } from '../../types/records'

export type Page = 'home' | 'itinerary' | 'messages' | 'alternatives' | 'settings' | 'bookings' | 'chat'
export type Tone = 'warn' | 'ok' | 'neutral'

/** onMenu: 내 여행 목록(계정이 있을 때만) */
export function Header({ actionRef, onHome, onMenu, onSettings, onBookings }: {
  actionRef?: (node: HTMLSpanElement | null) => void
  onHome: () => void; onMenu?: () => void; onSettings?: () => void; onBookings?: () => void
}) {
  return (
    <header className="flex h-[66px] items-center justify-between gap-1">
      <span className="flex items-center gap-1">
        {onMenu && (
          <button type="button" onClick={onMenu} aria-label="내 여행 목록" className="-ml-2.5 grid size-11 place-items-center rounded-full text-icon">
            <Menu size={22} strokeWidth={2} aria-hidden />
          </button>
        )}
        <button type="button" onClick={onHome} aria-label="ReRoute 홈으로" className="flex min-h-11 items-center gap-1 text-[22px] max-[350px]:text-lg font-bold tracking-[-1px] text-primary">
          <CornerUpRight size={22} strokeWidth={2.4} aria-hidden /> ReRoute
        </button>
      </span>
      <span className="flex items-center gap-1">
        <span ref={actionRef} className="contents" />
        {onBookings && (
          <button type="button" onClick={onBookings} aria-label="예약 확인" className="grid size-11 place-items-center rounded-full text-icon">
            <Ticket size={20} strokeWidth={2} aria-hidden />
          </button>
        )}
        {onSettings && (
          <button type="button" onClick={onSettings} aria-label="여행 설정" className="grid size-11 place-items-center rounded-full text-icon">
            <SlidersHorizontal size={20} strokeWidth={2} aria-hidden />
          </button>
        )}
      </span>
    </header>
  )
}

export function Badge({ tone = 'warn', children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`badge ${tone === 'warn' ? '' : tone}`}>{children}</span>
}

export interface LineProps {
  icon: LucideIcon
  time?: ReactNode
  title: ReactNode
  detail?: ReactNode
  badge?: { text: string; tone: Tone }
  muted?: boolean
  action?: ReactNode
}

export function Line({ icon: Icon, time, title, detail, badge, muted, action }: LineProps) {
  return (
    <div className={`flex w-full items-center gap-3 border-b border-line py-[15px] text-left last:border-0 max-[370px]:gap-[7px] ${muted ? 'opacity-55' : ''}`}>
      <span className="grid size-[42px] flex-none place-items-center rounded-[15px] bg-icon-bg text-icon max-[370px]:w-[34px]">
        <Icon size={22} strokeWidth={1.8} aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <b className="block">{time && <span className="tabular-nums">{time}　</span>}{title}</b>
        {detail && <small className="mt-[3px] block text-[13px] text-sub">{detail}</small>}
      </div>
      {badge && <Badge tone={badge.tone}>{badge.text}</Badge>}
      {action}
    </div>
  )
}

const NAV: [Page, string, LucideIcon][] = [
  ['home', '홈', House], ['chat', '루티', Headset], ['itinerary', '내 일정', CalendarDays],
]

/** 하단 고정 CTA + 탭. 본문은 이 높이만큼 아래 여백을 둔다(main의 pb) */
export function BottomBar({ page, go, cta, showChat = true }: {
  page: Page; go: (p: Page) => void; cta?: ReactNode; showChat?: boolean
}) {
  return (
    <footer className="fixed bottom-0 left-1/2 z-20 w-[min(440px,100%)] -translate-x-1/2 bg-white px-[21px] pt-2.5 pb-[max(10px,env(safe-area-inset-bottom))] shadow-[0_-8px_20px_#12333311] max-[370px]:px-3.5">
      {cta}
      <nav className={`mt-2 flex items-end ${cta ? 'h-20' : 'h-[60px]'}`}>
        {NAV.filter(([p]) => showChat || p !== 'chat').map(([p, label, Icon]) => (
          <button key={p} type="button" onClick={() => go(p)} aria-current={page === p ? 'page' : undefined}
            className={`min-h-11 flex-1 p-1 text-xs transition-colors duration-200 ${page === p ? 'text-link' : 'text-mute'}`}>
            {p === 'chat' ? (
              // 가운데 챗봇만 바 위로 솟은 둥근 버튼. 색은 늘 루티 초록, 지금 탭이면 바깥 테두리로 표시
              <span className={`mx-auto mb-0.5 grid size-[58px] place-items-center rounded-full border-4 border-white bg-primary text-white shadow-[0_3px_10px_#12333340] ${page === p ? 'ring-2 ring-primary' : ''}`}>
                <Icon size={26} strokeWidth={2} aria-hidden />
              </span>
            ) : <Icon size={22} strokeWidth={1.8} className="mx-auto mb-[3px] block" aria-hidden />}
            {label}
          </button>
        ))}
      </nav>
    </footer>
  )
}

export function useToast() {
  const [text, setText] = useState<string | null>(null)
  const timer = useRef<number>(undefined)
  const toast = useCallback((t: string) => {
    window.clearTimeout(timer.current)
    setText(t)
    timer.current = window.setTimeout(() => setText(null), 2500)
  }, [])
  useEffect(() => () => window.clearTimeout(timer.current), [])
  const node = (
    <div role="status" aria-live="polite"
      className={`fixed bottom-[175px] left-1/2 z-30 w-max max-w-[90%] -translate-x-1/2 rounded-[14px] bg-toast px-4 py-3 text-white transition-opacity duration-200 ${text ? 'opacity-100' : 'pointer-events-none opacity-0'}`}>
      {text}
    </div>
  )
  return { toast, node }
}

export interface PageProps { r: Replay; trip: Trip; go: (p: Page) => void; demo: boolean }

/** 판단 근거: 계산식(코드가 낸 문장 그대로)과 원문 인용 */
export function Evidence({ summary, steps = [], quotes = [], sources }: {
  summary: string
  steps?: string[]
  quotes?: Citation[]
  sources: TripView['sources']
}) {
  if (!steps.length && !quotes.length) return null
  return (
    <details className="box">
      <summary>{summary}</summary>
      {steps.length > 0 && (
        <ol className="mt-2 list-decimal space-y-1 pl-5 text-[13px] text-sub">
          {steps.map((s) => <li key={s}>{s}</li>)}
        </ol>
      )}
      {quotes.map((c) => (
        <blockquote key={c.source_record_id + c.quote} className="mt-3 border-l-2 border-field pl-3 text-[13px]">
          <small className="block text-sub">{sources[c.source_record_id]?.label ?? '원문'}</small>
          “{c.quote}”
        </blockquote>
      ))}
    </details>
  )
}

export function Centered({ children }: { children: ReactNode }) {
  return <div className="fade-in flex min-h-[60dvh] flex-col items-center justify-center gap-3 text-center">{children}</div>
}

export function Busy({ text }: { text: string }) {
  return (
    <Centered>
      <LoaderCircle size={36} className="animate-spin text-primary" aria-hidden />
      <b>{text}</b>
      <p className="sub">잠시만 기다려 주세요.</p>
    </Centered>
  )
}

export function ErrorState({ onRetry }: { onRetry: () => void }) {
  return (
    <Centered>
      <RefreshCw size={36} className="text-warn" aria-hidden />
      <b>여행 정보를 불러오지 못했어요</b>
      <p className="sub">연결 상태를 확인한 뒤 다시 시도해 주세요.</p>
      <button type="button" className="primary mt-2 max-w-60" onClick={onRetry}>다시 시도</button>
    </Centered>
  )
}

export function EmptyState() {
  return (
    <Centered>
      <Inbox size={36} className="text-icon" aria-hidden />
      <b>아직 등록된 여행이 없어요</b>
      <p className="sub">항공권과 예약 정보가 들어오면 일정을 정리해 드릴게요.</p>
    </Centered>
  )
}
