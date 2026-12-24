// 목업의 공통 조각: 머리말, 일정 줄, 배지, 하단 고정 영역, 알림, 상태 화면
import { CalendarDays, ChevronLeft, CornerUpRight, Headset, House, Link2, LoaderCircle, Menu, RefreshCw, type LucideIcon } from 'lucide-react'
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type ComponentProps, type ReactNode } from 'react'
import type { Replay } from '../../hooks/useReplay'
import type { Trip, TripView } from '../../services/tripView'
import type { Citation } from '../../types/records'
import { myRoutie, Routie } from '../chat/Routie'

export type Page = 'home' | 'itinerary' | 'messages' | 'alternatives' | 'settings' | 'bookings' | 'chat'
export type Tone = 'warn' | 'ok' | 'neutral'

/** 왼쪽 메뉴에 여행 바꾸기·예약·연결·설정이 이름과 함께 모여 있다. 오른쪽은 메일·Slack 연결 하나만 둔다.
 *  actionRef: 루티 화면이 연결 버튼(확인 필요 점 포함)을 직접 그리는 자리 */
export function Header({ actionRef, onHome, onMenu, onConnections, alert }: {
  actionRef?: (node: HTMLSpanElement | null) => void
  onHome: () => void; onMenu?: () => void; onConnections?: () => void
  alert?: boolean // 연결이 빠졌거나 끊겼다
}) {
  return (
    <header className="flex h-[66px] items-center justify-between gap-1">
      <span className="flex items-center gap-0.5">
        {onMenu && (
          <button type="button" onClick={onMenu} aria-label="메뉴 열기" aria-haspopup="dialog" className="-ml-2.5 grid size-11 place-items-center rounded-full text-icon">
            <Menu size={22} strokeWidth={2} aria-hidden />
          </button>
        )}
        <button type="button" onClick={onHome} aria-label="ReRoute 홈으로" className="flex min-h-11 items-center gap-1 text-[22px] max-[350px]:text-lg font-bold tracking-[-1px] text-primary">
          <CornerUpRight size={22} strokeWidth={2.4} aria-hidden /> ReRoute
        </button>
      </span>
      <span className="-mr-2.5 flex items-center">
        <span ref={actionRef} className="contents" />
        {onConnections && (
          <button type="button" onClick={onConnections} aria-label={alert ? '연결 관리, 확인 필요' : '연결 관리'} className="relative grid size-11 place-items-center rounded-full text-icon">
            <Link2 size={21} strokeWidth={2} aria-hidden />
            {alert && <span className="absolute top-2 right-2 size-2 rounded-full bg-warn ring-2 ring-white" />}
          </button>
        )}
      </span>
    </header>
  )
}

/** 화면 맨 위 뒤로 가기. 어디로 가는지 이름을 적는다 */
export function BackLink({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} className="-ml-1.5 flex min-h-11 items-center gap-0.5 pr-3 text-sm font-medium text-sub">
      <ChevronLeft size={20} aria-hidden />{children}
    </button>
  )
}

export function Badge({ tone = 'warn', children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`badge ${tone === 'warn' ? '' : tone}`}>{children}</span>
}

export interface LineProps {
  icon: LucideIcon
  tint?: string
  time?: ReactNode
  title: ReactNode
  detail?: ReactNode
  badge?: { text: string; tone: Tone }
  muted?: boolean
  action?: ReactNode
}

export function Line({ icon: Icon, tint = 'bg-icon-bg text-icon', time, title, detail, badge, muted, action }: LineProps) {
  return (
    <div className={`flex w-full items-start gap-3.5 border-b border-line py-4 text-left last:border-0 ${muted ? 'opacity-60' : ''}`}>
      <span className={`mt-0.5 grid size-[42px] flex-none place-items-center rounded-[15px] max-[370px]:hidden ${tint}`}>
        <Icon size={20} strokeWidth={1.8} aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
          <b className="min-w-0 text-base leading-snug">{time && <span className="mr-2 tabular-nums">{time}</span>}{title}</b>
          {badge && <Badge tone={badge.tone}>{badge.text}</Badge>}
        </div>
        {detail && <small className="mt-0.5 block text-[14px] leading-snug text-sub">{detail}</small>}
      </div>
      {action}
    </div>
  )
}

const NAV: [Page, string, LucideIcon][] = [
  ['home', '홈', House], ['chat', '루티', Headset], ['itinerary', '내 일정', CalendarDays],
]

/** 루티에게 아직 보지 않은 소식이 있으면 아래 바의 루티 탭에 뱃지를 달고, 막 왔을 때는 말풍선도 띄운다 */
export const RoutieNews = createContext<{ mark?: 'urgent' | 'new'; bubble?: ReactNode }>({})

/** 하단 고정 CTA + 탭. 버튼 줄 수마다 높이가 달라, 잰 높이(--bar)를 main에 알려 본문 아래를 그만큼 비운다(main의 pb) */
export function BottomBar({ page, go, cta, showChat = true }: {
  page: Page; go: (p: Page) => void; cta?: ReactNode; showChat?: boolean
}) {
  const news = useContext(RoutieNews)
  const bar = useRef<HTMLElement>(null)
  // 그릴 때마다 잰다. 루티 화면은 버튼이 바뀌자마자 맨 아래로 내려가서, 늦게 재면 마지막 말이 가려진다
  useLayoutEffect(() => {
    const el = bar.current!
    const fit = () => el.closest('main')?.style.setProperty('--bar', `${el.offsetHeight}px`)
    fit()
    const resize = new ResizeObserver(fit)
    resize.observe(el, { box: 'border-box' }) // 아이폰은 주소창이 접힐 때 안쪽 여백만 바뀐다
    return () => resize.disconnect()
  })
  return (
    <footer ref={bar} className="tabbar fixed bottom-0 left-1/2 z-20 w-[min(440px,100%)] -translate-x-1/2 bg-white px-[21px] pt-2.5 pb-[max(10px,env(safe-area-inset-bottom))] shadow-[0_-8px_20px_#12333311] max-[370px]:px-3.5">
      {cta}
      <nav className={`relative mt-2 flex items-end ${cta ? 'h-20' : 'h-[60px]'}`}>
        {page !== 'chat' && news.bubble}
        {NAV.filter(([p]) => showChat || p !== 'chat').map(([p, label, Icon]) => (
          <button key={p} type="button" onClick={() => go(p)} aria-current={page === p ? 'page' : undefined}
            className={`min-h-11 flex-1 p-1 text-xs transition-colors duration-200 ${page === p ? 'text-primary' : 'text-mute'}`}>
            {p === 'chat' ? (
              // 가운데 챗봇만 바 위로 솟은 둥근 버튼. 색은 늘 루티 초록, 지금 탭이면 바깥 테두리로 표시
              <span className={`relative mx-auto mb-0.5 grid size-[58px] place-items-center rounded-full border-4 border-white bg-primary text-white shadow-[0_3px_10px_#12333340] ${page === p ? 'ring-2 ring-primary' : ''}`}>
                <Icon size={26} strokeWidth={2} aria-hidden />
                {news.mark && page !== 'chat' && <span className={`absolute -top-1 -right-1 grid size-5 place-items-center rounded-full border-2 border-white text-[11px] leading-none font-bold text-white ${news.mark === 'urgent' ? 'bg-alert' : 'bg-[#1d6fc0]'}`} aria-hidden>{news.mark === 'urgent' ? '!' : 'N'}</span>}
              </span>
            ) : <Icon size={22} strokeWidth={1.8} className="mx-auto mb-[3px] block" aria-hidden />}
            {label}{p === 'chat' && news.mark && page !== 'chat' && <span className="sr-only">, 새 소식 있음</span>}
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
      className={`fixed bottom-[175px] left-1/2 z-30 w-max max-w-[90%] -translate-x-1/2 rounded-2xl bg-toast px-4 py-3 text-sm font-medium text-white shadow-lg transition-opacity duration-200 ${text ? 'opacity-100' : 'pointer-events-none opacity-0'}`}>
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
    <details className="fold">
      <summary>{summary}</summary>
      {steps.length > 0 && (
        <ol className="list-decimal space-y-1 pl-5 text-[14px] text-sub">
          {steps.map((s) => <li key={s}>{s}</li>)}
        </ol>
      )}
      {quotes.map((c) => (
        <blockquote key={c.source_record_id + c.quote} className="mt-3 border-l-2 border-field pl-3 text-[14px]">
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

/** 화면 전체를 기다릴 때: 고른 루티가 살펴보고 있다. 금방 끝나면 깜빡이지 않게 0.3초 뒤에 나타난다 */
export function Busy({ text, hint }: { text: string; hint?: string }) {
  return (
    <div className="late flex min-h-[60dvh] flex-col items-center justify-center text-center">
      <div className="bg-[radial-gradient(ellipse_closest-side,#d8f5ed,transparent)] px-12 py-6">
        <Routie size={150} sheet={myRoutie()} pose="review" greet={false} />
      </div>
      <b role="status" className="text-lg">{text}</b>
      {hint && <p className="sub mt-1 text-sm">{hint}</p>}
    </div>
  )
}

export const Spinner = () => <LoaderCircle size={18} strokeWidth={2.6} className="spinner" aria-hidden />

/** 서버를 기다리는 버튼. 같은 busy를 나눠 쓰는 버튼 가운데 누른 것에만 도는 표시를 단다 */
export function WaitButton({ busy, disabled, onClick, children, ...rest }: ComponentProps<'button'> & { busy: boolean }) {
  const [pressed, setPressed] = useState(false)
  // 제출 버튼은 누른 뒤에 submit이 와서야 busy가 되므로 한 박자 뒤에 푼다
  useEffect(() => {
    if (busy) return
    const timer = window.setTimeout(() => setPressed(false))
    return () => clearTimeout(timer)
  }, [busy, pressed])
  const waiting = busy && pressed
  return (
    <button type="button" disabled={busy || disabled} aria-busy={waiting || undefined} {...rest}
      onClick={(e) => { setPressed(true); onClick?.(e) }}>
      {waiting && <><Spinner /> </>}{children}
    </button>
  )
}

/** 목록이 나올 자리. 금방 오면 보이지 않는다 */
export function SkeletonRows({ text }: { text: string }) {
  return (
    <div className="late">
      <p role="status" className="sr-only">{text}</p>
      {['w-[58%]', 'w-[44%]', 'w-[66%]'].map((w) => (
        <div key={w} aria-hidden className="grid min-h-14 animate-pulse content-center gap-2">
          <span className={`h-3.5 rounded-full bg-choice ${w}`} /><span className="h-2.5 w-[32%] rounded-full bg-choice" />
        </div>
      ))}
    </div>
  )
}

/** 몇 개 중 몇 개까지 했는지 아는 기다림 */
export function Meter({ done, total }: { done: number; total: number }) {
  return (
    <div role="progressbar" aria-valuenow={done} aria-valuemax={total} className="mt-2 h-1.5 overflow-hidden rounded-full bg-[#d5e3e2]">
      <div className="h-full rounded-full bg-primary transition-[width] duration-400 ease-out" style={{ width: `${total ? Math.min(100, done / total * 100) : 0}%` }} />
    </div>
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
