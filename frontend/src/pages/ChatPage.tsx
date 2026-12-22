import { ChevronRight, LoaderCircle, RotateCcw, ArrowUp, ArrowDown, CarTaxiFront, CalendarClock, BedDouble, CarFront, Route, Undo2 } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { FlightNotice } from '../components/bookings/GmailNotice'
import { VendorReplies as GmailReplies } from '../components/bookings/VendorReplies'
import { createPortal } from 'react-dom'
import { ChatLog, UserBubble } from '../components/chat/ChatLog'
import { chooseRoutie, myRoutie, Routie, ROUTIE_NAMES, type RoutieSheet } from '../components/chat/Routie'
import { Badge, BottomBar, type PageProps } from '../components/common/ui'
import { API_URL, ApiError, confirmCard, controlSlack, getTrip, replayReply, resetTrip, reviewChanges, sendChat, type ChatResult, type OnboardingTrip } from '../services/api'
import { ChangeReview } from '../components/ChangeReview'
import { VendorReplies } from '../components/chat/VendorReplies'
import { SlackPanel, SlackNoticeTarget } from '../components/chat/SlackPanel'
import { TripPicker } from '../components/chat/TripPicker'
import { ConnectionSheet } from '../components/chat/ConnectionSheet'
import { chooseTrip, type TripSummary } from '../services/api'
import { otherTopic } from '../services/tripTopic'
import { WeatherPanel } from '../components/chat/WeatherPanel'
import { WeatherNotice } from '../components/common/WeatherNotice'
import { WeatherRecommendation } from '../components/common/WeatherRecommendation'
import { activeWeather, missingWeather, weatherNotices } from '../services/tripView'

const QUICK = ['오늘 일정에 변동 있어?', '호텔 체크인 괜찮아?', '렌터카는 어떻게 됐어?', '이동 대안 보여줘']

const reason = (e: unknown) => (e instanceof ApiError && (e.status < 500 || e.status === 503) ? e.message : '서버 응답을 받지 못했어요. 잠시 뒤 다시 시도해 주세요.')

/** 여행 비서 루티(Routie, #111). 대화 기록은 서버(trip.chat)에만 있어 새로고침해도 그대로 돌아온다 */
export function ChatPage({ headerSlot, r, go, askBooking, onReselect, onConnect, onAdd, onRestart }: PageProps & {
  headerSlot: HTMLSpanElement | null
  onReselect: (id: string) => void
  askBooking: boolean // 온보딩(#167)을 막 끝냄: 인사 뒤에 예약이 있는지 묻는다
  onConnect: () => void // 예약이 있다고 답함: 읽어 올 곳 고르기
  onAdd: () => void // 예약이 없다고 답함: 직접 추가
  onRestart: (t: OnboardingTrip) => void
}) {
  const [trip, setTrip] = useState<OnboardingTrip | null>(null)
  const [linked, setLinked] = useState(true)
  const [text, setText] = useState('')
  const [suggestion, setSuggestion] = useState('')
  const [labels, setLabels] = useState<string[]>([])
  const request = useRef<{ id: string; trip?: string; text: string; pick?: { card_id: string; choice: number } } | null>(null)
  const [sending, setSending] = useState<string | null>(null) // 보내는 중이거나 보내지 못한 말
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [heldAt, setHeldAt] = useState<number | null>(null)
  const [sheet, setSheet] = useState(myRoutie)
  const picker = useRef<HTMLDialogElement>(null)
  const nameplate = (
    <button type="button" aria-label="루티 캐릭터 선택" aria-haspopup="dialog"
      className="relative -mt-2 inline-flex min-h-11 items-center justify-center"
      onClick={() => picker.current?.showModal()}>
      <span className="inline-flex items-center gap-0.5 rounded-full border border-[#cce9e3] bg-chosen-bg py-1 pr-2 pl-3.5 text-sm font-semibold leading-5 text-chosen">
        Routie <ChevronRight size={14} className="opacity-70" aria-hidden />
      </span>
    </button>
  )
  const [replies, setReplies] = useState(0) // 답을 받을 때마다 루티가 한 번 뛴다
  const [slackTarget, setSlackTarget] = useState<HTMLDivElement | null>(null)
  const [slack, setSlack] = useState<OnboardingTrip['slack']>()
  const end = useRef<HTMLDivElement>(null)
  const composer = useRef<HTMLFormElement>(null)
  const [showLatest, setShowLatest] = useState(false)
  const replyAnchor = useRef<HTMLDivElement>(null)

  const show = (t: OnboardingTrip) => {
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
    const footer = composer.current?.closest('footer')
    const marker = end.current
    if (!footer || !marker || typeof ResizeObserver === 'undefined') return
    const check = () => setShowLatest(marker.getBoundingClientRect().bottom > footer.getBoundingClientRect().top + 120)
    const resize = new ResizeObserver(() => {
      marker.style.height = 'max(0px, calc(' + footer.offsetHeight + 'px - 176px - env(safe-area-inset-bottom, 0px)))'
      check()
    })
    resize.observe(footer)
    const log = marker.parentElement?.querySelector('[role=log]')
    if (log) resize.observe(log)
    window.addEventListener('scroll', check, { passive: true })
    return () => {
      resize.disconnect()
      window.removeEventListener('scroll', check)
    }
  }, [trip?.expires_at, trip?.instance_id])

  useEffect(() => {
    // 긴 답변은 첫 줄부터 읽고 짧은 답변은 페이지 끝에서 멈춘다.
    if (replyAnchor.current && !sending && !error) replyAnchor.current.scrollIntoView({ block: 'start' })
    else if ((trip && trip.chat.length > 0) || sending || error) end.current?.scrollIntoView({ block: 'end' })
  }, [trip?.instance_id, trip?.chat.length, sending, error, replies])

  async function run(request: () => Promise<ChatResult>) {
    setBusy(true)
    setError(null)
    try {
      const res = await request()
      show(res.trip)
      setHeldAt(res.held ? res.trip.chat.length - 1 : null)
      setReplies((n) => n + 1)
      return true
    } catch (e) {
      setError(reason(e))
      return false
    } finally {
      setBusy(false)
    }
  }

  async function deliver(t: string, destination: OnboardingTrip, retry = false, pick?: { card_id: string; choice: number }) {
    if (!retry) request.current = { id: crypto.randomUUID(), trip: destination.instance_id, text: t, pick }
    const pending = request.current
    if (!pending || pending.trip !== destination.instance_id || pending.text !== t) return
    setSending(t)
    setText('')
    if (await run(() => sendChat(t, pending.id, pending.trip, pending.pick))) setSending(null)
  }

  async function say(t: string) {
    if (busy || !trip || trip.expires_at || !t.trim()) return
    const next = trip.instance_id && otherTopic(t, trip.label || '', labels)
    if (next) {
      setText(t)
      setSuggestion(next)
    } else await deliver(t, trip)
  }

  async function pick(target: TripSummary | string | null) {
    if (busy || !trip) return
    setBusy(true)
    setError(null)
    try {
      const selected = target ? await chooseTrip(target) : trip
      if (target) {
        request.current = null
        if (!suggestion) setText('')
        setHeldAt(null)
        setSending(null)
        setReplies(0)
        show(selected)
      }
      if (suggestion) await deliver(text, selected)
    } catch (e) {
      setError(reason(e))
    } finally {
      setBusy(false)
    }
  }

  async function confirm(cardId: string, ok: boolean) {
    // 실패해도 서버는 처리했을 수 있어 지금 상태를 다시 읽는다
    if (!(await run(() => confirmCard(cardId, ok)))) await getTrip().then(show, () => undefined)
  }

  async function restart() {
    if (!trip) return
    setBusy(true)
    try {
      const fresh = await resetTrip(trip.scenario_id === 'custom' ? 'S1' : trip.scenario_id)
      r.resetAfterChat()
      onRestart(fresh)
    } catch (e) {
      setError(reason(e))
      setBusy(false)
    }
  }

  const lastChange = trip?.schedule_log.at(-1)
  const live = trip && r.weather.data?.trip_key === (trip.instance_id ?? trip.trip_id) ? r.weather.data : undefined
  const missing = trip && !trip.schedule_log.length && !live?.watches.length ? missingWeather(trip.steps, trip.items) : []
  const notices = trip ? activeWeather(trip.items, live, trip.schedule_log.length ? [] : weatherNotices(trip.steps, trip.items)) : []
  const asking = askBooking && !trip?.chat.length // 답 대신 말을 걸면 버튼은 접는다
  const last = trip?.chat.at(-1)
  const taxiQuestions = trip?.scenario_id === 'custom' ? [
    ...(Object.keys(trip.taxi_airports ?? {}).length ? ['공항 택시 견적 보여줘'] : []),
    ...(trip.taxi_airports ? ['장소 간 택시 견적'] : []),
    ...(trip.airport_taxi ? ['저장한 공항 택시 견적 보여줘'] : []),
    ...(trip.has_place_taxi ? ['저장한 장소 간 택시 견적 보여줘'] : []),
  ] : []
  const waiting = !!last?.card && last.role === 'assistant' // 확인 카드에 답을 기다리는 중
  const quick = API_URL && trip && !trip.expires_at && !asking && last?.card?.action?.type !== 'airport_taxi' && (
    <div className="mb-2 flex w-full min-w-0 gap-2 pr-5 [mask-image:linear-gradient(to_right,black_95%,transparent)] overflow-x-auto overscroll-x-contain whitespace-nowrap [scrollbar-width:none] [&::-webkit-scrollbar]:hidden [&>button]:inline-flex [&>button]:shrink-0 [&>button]:items-center [&>button]:gap-1.5 [&>button:hover]:bg-chosen-bg [&_svg]:text-primary" aria-label="빠른 질문" role="group">
      {lastChange?.after && !lastChange.undo && !trip.chat.at(-1)?.card && (
        <button disabled={busy} type="button" className="min-h-11 rounded-full border border-[#dce9e7] bg-[#f8fbfa] px-3.5 text-[13px] font-medium"
          onClick={() => say('마지막 일정 변경 되돌리기')}><Undo2 size={15} aria-hidden />마지막 일정 변경 되돌리기</button>
      )}
      {[...taxiQuestions, ...QUICK].map((q) => {
        const Icon = q.includes('택시') ? CarTaxiFront : q.includes('호텔') ? BedDouble
          : q.includes('렌터카') ? CarFront : q.includes('이동') ? Route : CalendarClock
        return (
        <button disabled={busy} key={q} type="button" onClick={() => say(q)} className="min-h-11 rounded-full border border-[#dce9e7] bg-[#f8fbfa] px-3.5 text-[13px] font-medium"><Icon size={16} aria-hidden />{q}</button>
        )
      })}
    </div>
  )
  const welcome = trip && !trip.expires_at && trip.chat.length === 0 && !sending && !busy && !error &&
    !askBooking && !trip.gmail_monitor?.notice && !slack?.notices?.length && !notices.length && !missing.length && !live && !trip.vendor_requests.length
  const pose = error ? 'failed' : busy ? 'running' : waiting ? 'waiting' : 'idle'
  return (
    <>
      <div className="fade-in">
        <h1 className="sr-only">루티</h1>
        <dialog ref={picker} aria-label="루티 캐릭터 선택" className="fixed inset-0 m-auto w-[min(92vw,360px)] rounded-3xl bg-white p-4 shadow-xl backdrop:bg-black/40">
          <h2 className="mt-0 text-center">루티 캐릭터 선택</h2>
          <div className="my-3 grid grid-cols-4 gap-1">
            {(Object.keys(ROUTIE_NAMES) as RoutieSheet[]).map(id => (
              <button key={id} type="button" aria-label={ROUTIE_NAMES[id]} aria-pressed={sheet === id}
                className="grid place-items-center rounded-xl py-2 aria-pressed:bg-chosen-bg aria-pressed:ring-2 aria-pressed:ring-primary"
                onClick={() => { chooseRoutie(id); setSheet(id); picker.current?.close() }}>
                <Routie sheet={id} size={56} still />
              </button>
            ))}
          </div>
          <button type="button" className="link min-h-11 w-full" onClick={() => picker.current?.close()}>닫기</button>
        </dialog>
        {trip && <div className={'sticky top-0 z-10 mb-3 grid min-h-14 items-center gap-x-1 ' +
          (welcome ? 'grid-cols-[1fr_auto]' : 'grid-cols-[1fr_auto_1fr]')}>
          <div aria-hidden="true" className="pointer-events-none absolute -inset-x-1 -top-1 -bottom-6 -z-10 bg-linear-to-b from-white/95 via-white/70 to-white/20 backdrop-blur-[2px] [mask-image:linear-gradient(black_70%,transparent)]" />
          {trip.instance_id ? <TripPicker trip={trip} suggestion={suggestion} busy={busy} onPick={pick} onReselect={onReselect}
            onClose={() => setSuggestion('')} onList={setLabels} /> :
            <span className="min-w-0 break-words text-sm font-bold text-chosen">{trip.label || '내 여행'}</span>}
          {!welcome && (
            <div className="flex flex-col items-center">
              <div className="bg-[radial-gradient(ellipse_closest-side,#dcf6ef,transparent)] drop-shadow-[0_3px_3px_rgba(0,85,75,0.12)]">
                <Routie size={100} sheet={sheet} pose={pose} burstKey={replies} />
              </div>
              {nameplate}
            </div>
          )}
          <div className="flex min-w-0 flex-wrap items-center justify-end">
            {!trip.expires_at && trip.scenario_id !== 'custom' && (
              <button type="button" aria-label="시연 초기화" className="link grid size-11 shrink-0 place-items-center" disabled={busy} onClick={restart}>
                <RotateCcw size={16} aria-hidden />
              </button>
            )}
            {!trip.expires_at && headerSlot && createPortal(<ConnectionSheet key={trip.instance_id} trip={{ ...trip, slack: slack ?? trip.slack }} error={error} onUpdate={busy ? undefined : show} onBookings={() => go('bookings')}>
              <SlackNoticeTarget.Provider value={{ target: slackTarget, onStatus: setSlack }}>
                <SlackPanel key={trip.instance_id} initial={trip.slack} busy={busy} onConfirm={confirm}
                  onAsked={() => void getTrip().then(show, () => undefined)}
                  onAction={(action, value, lookback, consent) => void run(() => controlSlack(action, value, lookback, consent))} />
              </SlackNoticeTarget.Provider>
            </ConnectionSheet>, headerSlot)}
          </div>
        </div>}
        {trip?.expires_at && <p className="sub text-center">종료된 여행이에요. {new Date(trip.expires_at).toLocaleDateString('ko-KR')}에 삭제돼요.</p>}
        {trip?.gmail_monitor && <FlightNotice monitor={trip.gmail_monitor} />}
        <GmailReplies replies={trip?.vendor_replies} />

        {!API_URL && <div className="box"><b>지금은 루티와 대화할 수 없어요</b><p className="sub">서버에 연결되어 있지 않아요. 다른 화면은 그대로 볼 수 있어요.</p></div>}
        {trip && !linked && <p className="box text-sm">다른 화면과 서버의 진행 단계가 달라요. 여기서 바꾼 내용은 다른 화면에 반영되지 않아요.</p>}

        <div role="log" aria-live="polite" aria-label="대화">
          {welcome && <div className="flex min-h-[max(190px,calc(100dvh-370px))] flex-col items-center justify-center text-center">
            <div className="relative isolate">
              <div aria-hidden className="absolute -inset-x-16 -inset-y-12 -z-10 bg-[radial-gradient(ellipse_closest-side,#d8f5ed,transparent)]" />
              <Routie size={128} sheet={sheet} />
            </div>
            {nameplate}
            <p className="mt-3 text-xl font-bold tracking-tight">무엇을 도와드릴까요?</p>
            <p className="mt-1 text-sm text-sub">일정 확인부터 이동 방법까지 도와드릴게요.</p>
          </div>}
          {trip && askBooking && (
            <>
              <div className="my-5 text-base leading-[1.65]">이미 예약된 일정이 있나요?</div>
              {asking && !sending && (
                <div role="group" aria-label="이미 예약된 일정이 있나요?" className="mt-3 flex gap-2">
                  <button type="button" className="min-h-11 flex-1 rounded-xl bg-primary px-3 text-white" onClick={onConnect}>있어요, 불러올게요</button>
                  <button type="button" className="min-h-11 flex-1 rounded-xl border border-field bg-white px-3" onClick={onAdd}>없어요, 직접 넣을래요</button>
                </div>
              )}
            </>
          )}
          {trip && notices.map(w => live?.watches.length
            ? <a key={w.item_id} className="box block text-sm font-semibold text-primary" href={`#weather-${w.item_id}`}>
              {w.name} · {w.hazards?.join(' · ') ?? '비'} · {w.restrict_travel ? '이동 추천 보류' : '예보 보기 ↓'}
            </a>
            : <WeatherNotice key={w.item_id} advice={w} tz={trip.tz} />)}
          {missing.length > 0 && <p className="box">{missing.join(', ')} 일정은 예보가 부족해 이동 추천을 보류해요.</p>}
          {trip && <ChatLog animateLatest={replies > 0} key={trip.instance_id} chat={trip.chat} tz={trip.tz} heldAt={heldAt} busy={busy} replyAnchor={replyAnchor}
            onConfirm={confirm} onChoose={(choice, pick) => deliver(choice, trip, false, pick)} />}
          {trip?.response_review && !trip.expires_at && (
            <ChangeReview review={trip.response_review} busy={busy} onAction={async action => {
              setBusy(true)
              setError(null)
              try {
                show(await reviewChanges(trip, action))
              } catch (e) {
                setError(reason(e))
                if (e instanceof ApiError && e.status === 412) open()
              } finally {
                setBusy(false)
              }
            }} />
          )}
          {trip?.airport_taxi_notice && last?.text !== trip.airport_taxi_notice && <p role="status" className="my-5 text-base leading-[1.65]">{trip.airport_taxi_notice}</p>}
          {sending && <UserBubble text={sending} />}
          {(busy || (API_URL && !trip && !error)) && (
            <p className="sub mt-4 flex items-center gap-2"><LoaderCircle size={16} className="animate-spin" aria-hidden />
              {trip ? '루티가 확인하고 있어요' : '루티를 부르고 있어요.'}</p>
          )}
        </div>
        {error && (
          <div role="alert" className="box">
            <p className="text-warn">{error}</p>
            {!trip ? <button type="button" className="link" onClick={open}>다시 시도</button>
              : sending && <button type="button" className="link" disabled={busy} onClick={() => deliver(sending, trip, true)}>다시 보내기</button>}
          </div>
        )}

        {trip && !trip.expires_at && live && <WeatherPanel key={live.trip_key} data={live} error={r.weather.error}
          items={trip.items} tz={trip.tz} busy={busy || !!r.weather.saving} onChange={r.weather.change}
          recommendation={w => <WeatherRecommendation watch={w} weather={r.weather} busy={busy} onTrip={show} />} />}
        <div ref={setSlackTarget} aria-live="polite" className="empty:hidden" />

        {trip && <VendorReplies items={trip.items} tz={trip.tz} busy={busy} onReplay={async (id, outcome) => {
          if (!(await run(() => replayReply(id, outcome)))) await getTrip().then(show, () => undefined)
        }} />}

        {!!trip?.vendor_requests.length && (
          <details className="box">
            <summary>업체 변경 요청 {trip.vendor_requests.length}건</summary>
            <p className="sub">시연용 모의 발송이에요. 실제로 보내지 않았어요.</p>
            {trip.vendor_requests.map((v, i) => (
              <p key={i} className="mt-3 text-sm">{v.simulated && <Badge tone="neutral">모의 발송</Badge>} {v.text}</p>
            ))}
          </details>
        )}
        <div ref={end} className="h-12 scroll-mb-[calc(184px+env(safe-area-inset-bottom))]" />
      </div>
      <BottomBar page="chat" go={go} cta={API_URL && !trip?.expires_at && (
        <>
          {showLatest && <div className="absolute inset-x-0 bottom-full mb-3 flex justify-center pointer-events-none">
            <button type="button" aria-label="최신 대화로 이동" className="pointer-events-auto grid size-11 place-items-center rounded-full border border-field bg-white text-primary shadow-md"
              onClick={() => window.scrollTo({ top: document.documentElement.scrollHeight, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })}>
              <ArrowDown size={20} aria-hidden />
            </button>
          </div>}
          {quick}
          <form ref={composer} className="flex items-end gap-1 rounded-[26px] border border-[#cbdedb] bg-white p-1 pl-4 shadow-[0_2px_8px_#15463d09] transition-shadow focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/10" onSubmit={(e: FormEvent) => { e.preventDefault(); void say(text) }}>
            <textarea rows={1} value={text}
              onKeyDown={e => {
                if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing || e.keyCode === 229) return
                e.preventDefault()
                e.currentTarget.form?.requestSubmit()
              }} onChange={(e) => setText(e.target.value)} maxLength={500} disabled={!trip} enterKeyHint="send"
              aria-label="루티에게 보낼 말" placeholder="루티에게 물어보세요"
              className="max-h-28 min-h-11 min-w-0 flex-1 resize-none bg-transparent py-2.5 text-base leading-6 placeholder:text-[#657d81] focus-visible:outline-none [field-sizing:content]" />
            <button type="submit" aria-label="보내기" disabled={busy || !trip || !text.trim()}
              className="grid size-11 flex-none place-items-center rounded-full bg-primary text-white transition-colors disabled:bg-[#eaf3f1] disabled:text-[#73928c]">
              <ArrowUp size={23} strokeWidth={2.4} aria-hidden />
            </button>
          </form>
        </>
      )} />
    </>
  )
}
