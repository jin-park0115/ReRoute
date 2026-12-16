import { LoaderCircle, RotateCcw, SendHorizontal } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { KakaoControl } from '../components/chat/KakaoControl'
import { ChatLog, UserBubble } from '../components/chat/ChatLog'
import { airport } from '../components/common/labels'
import { Badge, BottomBar, type PageProps } from '../components/common/ui'
import { API_URL, ApiError, confirmCard, getTrip, resetTrip, sendChat, type ChatResult } from '../services/api'
import type { ServerTrip } from '../types/records'

const QUICK = ['오늘 일정에 변동 있어?', '호텔 체크인 괜찮아?', '렌터카는 어떻게 됐어?']

const reason = (e: unknown) => (e instanceof ApiError && e.status < 500 ? e.message : '서버 응답을 받지 못했어요. 잠시 뒤 다시 시도해 주세요.')

/** 여행 비서 루티(Routie, #111). 대화 기록은 서버(trip.chat)에만 있어 새로고침해도 그대로 돌아온다 */
export function ChatPage({ r, go }: PageProps) {
  const [trip, setTrip] = useState<ServerTrip | null>(null)
  const [linked, setLinked] = useState(true)
  const [text, setText] = useState('')
  const [sending, setSending] = useState<string | null>(null) // 보내는 중이거나 보내지 못한 말
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [heldAt, setHeldAt] = useState<number | null>(null)
  const end = useRef<HTMLDivElement>(null)

  const show = (t: ServerTrip) => {
    setTrip(t)
    setLinked(r.sync(t))
  }

  const open = useCallback(() => {
    if (!API_URL) return
    setError(null)
    r.openChat().then(show, (e) => setError(reason(e)))
  // 화면을 열 때 한 번만 읽는다(기록을 바꾸면 key가 바뀌어 새로 열린다)
  }, [])
  useEffect(open, [open])
  useEffect(() => {
    if (trip?.chat.length || sending || error) end.current?.scrollIntoView({ block: 'end' })
  }, [trip?.chat.length, sending, error])
  const [delayed, setDelayed] = useState(false)
  // PC에서 읽는 작업은 서버가 맡는다. 화면은 감지 중에만 서버의 최신 대화를 받는다.
  const watching = trip?.kakao_watch?.status === 'active'
  useEffect(() => {
    if (!watching || busy) return
    let cancelled = false
    let timer: number
    async function refresh() {
      try {
        const current = await getTrip(5000)
        if (cancelled) return
        setDelayed(false)
        setTrip(current)
      } catch {
        if (!cancelled) setDelayed(true)
      } finally {
        if (!cancelled) timer = window.setTimeout(refresh, 3000)
      }
    }
    timer = window.setTimeout(refresh, 3000)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [watching, busy])


  async function run(request: () => Promise<ChatResult>) {
    setBusy(true)
    setError(null)
    try {
      const res = await request()
      show(res.trip)
      setHeldAt(res.held ? res.trip.chat.length - 1 : null)
      return true
    } catch (e) {
      setError(reason(e))
      return false
    } finally {
      setBusy(false)
    }
  }

  async function say(t: string) {
    if (busy || !trip || !t.trim()) return
    setSending(t)
    setText('')
    if (await run(() => sendChat(t))) setSending(null)
  }

  async function confirm(cardId: string, ok: boolean) {
    // 실패해도 서버는 처리했을 수 있어 지금 상태를 다시 읽는다
    if (!(await run(() => confirmCard(cardId, ok)))) await getTrip().then(show, () => undefined)
  }

  async function restart() {
    if (!trip) return
    setBusy(true)
    try {
      await resetTrip(trip.scenario_id)
      r.reset()
    } catch (e) {
      setError(reason(e))
      setBusy(false)
    }
  }

  const place = airport(r.view?.flight?.location) || '내'
  return (
    <>
      <div className="fade-in">
        <div className="flex items-start justify-between gap-2">
          <h1>루티 <span className="text-base font-semibold tracking-normal text-sub" lang="en">Routie</span></h1>
          {trip && (
            <button type="button" className="link flex flex-none items-center gap-1" disabled={busy} onClick={restart}>
              <RotateCcw size={15} aria-hidden /> 시연 초기화
            </button>
          )}
        </div>
        <p className="sub">{place} 여행 일정과 연결된 여행 비서예요</p>

        {!API_URL && <div className="box"><b>지금은 루티와 대화할 수 없어요</b><p className="sub">서버에 연결되어 있지 않아요. 다른 화면은 그대로 볼 수 있어요.</p></div>}
        {trip && !linked && <p className="box text-sm">다른 화면과 서버의 진행 단계가 달라요. 여기서 바꾼 내용은 다른 화면에 반영되지 않아요.</p>}

        {trip?.kakao_watch && /^https?:\/\/(localhost|127\.0\.0\.1)(:|$)/.test(API_URL) && (
          <KakaoControl watch={trip.kakao_watch} busy={busy} send={say} />
        )}
        {delayed && watching && <p role="alert" className="sub">서버에 연결할 수 없어 감지 상태를 확인하고 있어요.</p>}
        <div role="log" aria-live="polite" aria-label="대화">
          {trip && <div className="box mr-8 rounded-tl-md">안녕하세요, 여행 비서 루티예요. 일정이 어떻게 됐는지 묻거나, 바꾸고 싶은 것을 말씀해 주세요. 바꾸기 전에는 꼭 확인을 받을게요.</div>}
          {trip && <ChatLog chat={trip.chat} kakaoCards={trip.kakao_cards} watchRoom={trip.kakao_watch?.room} watchingPending={trip.kakao_watch?.status === 'pending'} tz={trip.tz} heldAt={heldAt} busy={busy} onConfirm={confirm} />}
          {sending && <UserBubble text={sending} />}
          {(busy || (API_URL && !trip && !error)) && (
            <p className="sub mt-4 flex items-center gap-2"><LoaderCircle size={16} className="animate-spin" aria-hidden />
              {trip ? '확인하고 있어요' : '루티를 부르고 있어요. 서버가 쉬고 있었다면 1분쯤 걸려요.'}</p>
          )}
        </div>
        {error && (
          <div role="alert" className="box">
            <p className="text-warn">{error}</p>
            {!trip ? <button type="button" className="link" onClick={open}>다시 시도</button>
              : sending && <button type="button" className="link" disabled={busy} onClick={() => say(sending)}>다시 보내기</button>}
          </div>
        )}

        {!!trip?.vendor_requests.length && (
          <details className="box">
            <summary>업체 변경 요청 {trip.vendor_requests.length}건</summary>
            <p className="sub">시연용 모의 발송이에요. 실제로 보내지 않았어요.</p>
            {trip.vendor_requests.map((v, i) => (
              <p key={i} className="mt-3 text-sm">{v.simulated && <Badge tone="neutral">모의 발송</Badge>} {v.text}</p>
            ))}
          </details>
        )}
        {trip && !busy && (
          <div className="mt-4 flex flex-wrap gap-2" aria-label="빠른 질문" role="group">
            {QUICK.map((q) => (
              <button key={q} type="button" onClick={() => say(q)} className="min-h-11 rounded-3xl border border-field px-4 text-sm font-normal">{q}</button>
            ))}
          </div>
        )}
        <div ref={end} className="scroll-mb-[184px]" />
      </div>
      <BottomBar page="chat" go={go} cta={API_URL && (
        <form className="flex items-center gap-2" onSubmit={(e: FormEvent) => { e.preventDefault(); void say(text) }}>
          <input value={text} onChange={(e) => setText(e.target.value)} maxLength={500} disabled={!trip} enterKeyHint="send"
            aria-label="루티에게 보낼 말" placeholder="루티에게 물어보세요"
            className="min-h-[52px] min-w-0 flex-1 rounded-2xl border border-field bg-white px-4 text-base" />
          <button type="submit" aria-label="보내기" disabled={busy || !trip || !text.trim()}
            className="grid size-[52px] flex-none place-items-center rounded-2xl bg-primary text-white disabled:bg-[#b8c7c9]">
            <SendHorizontal size={22} aria-hidden />
          </button>
        </form>
      )} />
    </>
  )
}
