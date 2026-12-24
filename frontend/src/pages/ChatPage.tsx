import { PlaceNames } from '../components/chat/Emphasis'
import { Check, ChevronRight, ArrowUp, ArrowDown, CarTaxiFront, CalendarClock, BedDouble, CarFront, Route, Undo2 } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { FlightNotice, flightHeadline, flightNotices, flightStatus } from '../components/bookings/GmailNotice'
import { FlightQuestions } from '../components/bookings/FlightQuestions'
import { VendorReplies as GmailReplies } from '../components/bookings/VendorReplies'
import { createPortal } from 'react-dom'
import { askedAgain, ChatLog, UserBubble, hasTalk } from '../components/chat/ChatLog'
import { chooseRoutie, myRoutie, Routie, ROUTIE_NAMES, type RoutieSheet } from '../components/chat/Routie'
import { BottomBar, Busy, type PageProps } from '../components/common/ui'
import { answerFlight, API_URL, ApiError, clearChat, confirmCard, controlSlack, getTrip, replayReply, resetTrip, reviewChanges, sendChat, type ChatResult, type OnboardingTrip } from '../services/api'
import { ChangeReview } from '../components/ChangeReview'
import { VendorReplies } from '../components/chat/VendorReplies'
import { AlertMark, goTo, SirenBubble, Slot, useArrivals, useSeen, type Arrival } from '../components/chat/arrivals'
import { noticeKey, SlackPanel, SlackNoticeTarget } from '../components/chat/SlackPanel'
import { TripPicker } from '../components/chat/TripPicker'
import { ConnectionSheet } from '../components/chat/ConnectionSheet'
import { chooseTrip, type TripSummary } from '../services/api'
import { otherTopic } from '../services/tripTopic'
import { WeatherPanel, weatherSpeaks } from '../components/chat/WeatherPanel'
import { WeatherNotice } from '../components/common/WeatherNotice'
import { WeatherRecommendation } from '../components/common/WeatherRecommendation'
import { lateReview, mailKey, urgentCall, type DemoNews } from '../services/news'
import { activeWeather, missingWeather, weatherNotices } from '../services/tripView'

const QUICK = ['오늘 일정에 변동 있어?', '호텔 체크인 괜찮아?', '렌터카는 어떻게 됐어?', '이동 대안 보여줘']

const reason = (e: unknown) => (e instanceof ApiError && (e.status < 500 || e.status === 503) ? e.message : '서버 응답을 받지 못했어요. 잠시 뒤 다시 시도해 주세요.')

/** 여행 비서 루티(Routie, #111). 대화 기록은 서버(trip.chat)에만 있어 새로고침해도 그대로 돌아온다 */
export function ChatPage({ story, heard, onHeard, jump, onJumped, headerSlot, r, go, demo, askBooking, onReselect, onConnect, onAdd, onRestart, onOpenTrip, linking, onLinked, restartAsked, onRestartAsked, needsLink, onSlack }: PageProps & {
  story: DemoNews | null // 시연 이벤트로 생긴 루티의 소식
  heard: boolean // 그 소식을 닫았거나 봤다
  onHeard: () => void
  jump: boolean // 다른 화면에서 급한 말풍선을 눌러 들어왔다: 그 소식으로 옮긴다
  onJumped: () => void
  linking?: boolean // 메뉴나 다른 화면에서 연결 관리를 눌러 들어옴
  onLinked?: () => void
  headerSlot: HTMLSpanElement | null
  onReselect: (id: string) => void
  askBooking: boolean // 온보딩(#167)을 막 끝냈거나 새 여행을 만듦: 인사 뒤에 예약이 있는지 묻는다
  onConnect: () => void // 예약이 있다고 답함: 읽어 올 곳 고르기
  onAdd: () => void // 예약이 없다고 답함: 직접 추가
  onRestart: (t: OnboardingTrip) => void
  restartAsked: boolean // 메뉴에서 '처음부터 다시 하기'를 눌렀다: 확인창을 띄운다
  onRestartAsked: () => void
  onSlack?: (seen: { id?: string; status?: OnboardingTrip['slack'] }) => void // 다른 화면의 연결 표시에 쓴다
  needsLink?: boolean // 연결이 빠졌거나 끊겼다: 연결 아이콘에 점을 찍는다
  onOpenTrip: (t: OnboardingTrip, from: OnboardingTrip) => void // 새 여행을 만들거나 다른 여행으로 바꿈
}) {
  const [trip, setTrip] = useState<OnboardingTrip | null>(null)
  const [linked, setLinked] = useState(true)
  const [text, setText] = useState('')
  const input = useRef<HTMLTextAreaElement>(null)
  const [suggestion, setSuggestion] = useState('')
  const [labels, setLabels] = useState<string[]>([])
  const request = useRef<{ id: string; trip?: string; text: string; pick?: { card_id: string; choice: number } } | null>(null)
  const [sending, setSending] = useState<string | null>(null) // 보내는 중이거나 보내지 못한 말
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [heldAt, setHeldAt] = useState<number | null>(null)
  const [sheet, setSheet] = useState(myRoutie)
  const picker = useRef<HTMLDialogElement>(null)
  const restarting = useRef<HTMLDialogElement>(null)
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
  const [closing, setClosing] = useState(false) // 닫은 변경 안내가 접히는 동안
  const [slots, setSlots] = useState<Record<string, HTMLElement | null>>({})
  const setSlot = useCallback((name: string, el: HTMLElement | null) => setSlots(old => old[name] === el ? old : { ...old, [name]: el }), [])
  const [slack, setSlack] = useState<OnboardingTrip['slack']>()
  const slackTrip = trip?.instance_id
  useEffect(() => { if (slack && slackTrip) onSlack?.({ id: slackTrip, status: slack }) }, [slack, slackTrip, onSlack])
  const end = useRef<HTMLDivElement>(null)
  const composer = useRef<HTMLFormElement>(null)
  const [showLatest, setShowLatest] = useState(false)
  // 맨 아래를 따라가는 중인지. 위로 올려 읽는 동안에는 새 말이 와도 화면을 옮기지 않고 '새 메시지'로 알린다
  const follow = useRef(true)
  const [unread, setUnread] = useState(false)
  const shown = useRef({ trip: '', length: 0, news: 0 })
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
    const below = () => marker.getBoundingClientRect().bottom > footer.getBoundingClientRect().top + 120
    const check = () => setShowLatest(below())
    let y = window.scrollY
    const moved = () => {
      const up = window.scrollY < y - 2
      y = window.scrollY
      check()
      if (!below()) { follow.current = true; setUnread(false) } else if (up) follow.current = false
    }
    const resize = new ResizeObserver(() => {
      marker.style.height = 'max(0px, calc(' + footer.offsetHeight + 'px - 176px - env(safe-area-inset-bottom, 0px)))'
      check()
    })
    resize.observe(footer)
    const log = marker.parentElement?.querySelector('[role=log]')
    if (log) resize.observe(log)
    window.addEventListener('scroll', moved, { passive: true })
    return () => {
      resize.disconnect()
      window.removeEventListener('scroll', moved)
    }
  }, [trip?.expires_at, trip?.instance_id])


  /** 새 답변은 첫 줄부터, 없으면 맨 아래로 */
  function toLatest() {
    const behavior = matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'
    follow.current = true
    if (unread && replyAnchor.current) replyAnchor.current.scrollIntoView({ block: 'start', behavior })
    else window.scrollTo({ top: document.documentElement.scrollHeight, behavior })
    setUnread(false)
  }

  async function run(request: () => Promise<ChatResult>) {
    follow.current = true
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
    if (!pending || pending.trip !== destination.instance_id || pending.text !== t) return false
    setSending(t)
    setText('')
    const sent = await run(() => sendChat(t, pending.id, pending.trip, pending.pick))
    if (sent) setSending(null)
    return sent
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
      // 못 보낸 말은 이 화면에 남겨 다시 보낼 수 있게 하고, 온보딩은 다음에 열 때 뜬다
      if (suggestion && !await deliver(text, selected)) return
      if (target) onOpenTrip(selected, trip)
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
      let fresh = await resetTrip(trip.scenario_id === 'custom' ? 'S1' : trip.scenario_id)
      if (fresh.chat.length) fresh = await clearChat() // 로그인한 여행은 초기화해도 대화가 남는다. 확인창에 적은 대로 함께 지운다
      r.resetAfterChat()
      onRestart(fresh)
    } catch (e) {
      setError(reason(e))
      setBusy(false)
    }
  }

  const canRestart = !!trip && !trip.expires_at && trip.scenario_id !== 'custom'
  useEffect(() => {
    if (!restartAsked || !trip) return
    if (canRestart && !restarting.current?.open) restarting.current?.showModal()
    onRestartAsked()
  }, [restartAsked, canRestart, trip, onRestartAsked])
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
  const chip = 'relative inline-flex min-h-9 shrink-0 items-center after:absolute after:inset-x-0 after:-inset-y-1 gap-1.5 rounded-full border border-field/70 bg-white px-3.5 text-[13px] font-medium hover:bg-surface'
  const quick = API_URL && trip && !trip.expires_at && !asking && last?.card?.action?.type !== 'airport_taxi' && <>
      {lastChange?.after && !lastChange.undo && !trip.chat.at(-1)?.card && (
        <button disabled={busy} type="button" className={chip}
          onClick={() => say('마지막 일정 변경 되돌리기')}><Undo2 size={16} aria-hidden />마지막 일정 변경 되돌리기</button>
      )}
      {[...QUICK, ...taxiQuestions].map((q) => {
        const [Icon, color] = q.includes('택시') ? [CarTaxiFront, 'text-[#20765a]'] as const : q.includes('호텔') ? [BedDouble, 'text-[#5b49b8]'] as const
          : q.includes('렌터카') ? [CarFront, 'text-[#20765a]'] as const : q.includes('이동') ? [Route, 'text-[#1d5fb8]'] as const : [CalendarClock, 'text-[#bf3a6b]'] as const
        return <button disabled={busy} key={q} type="button" onClick={() => say(q)} className={chip}><Icon size={16} className={color} aria-hidden />{q}</button>
      })}
  </>
  // 바깥에서 온 소식은 루티가 그때 한 말처럼 대화 순서에 놓는다. 뒤에 나눈 대화가 아래로 이어진다
  const notes = trip?.gmail_monitor ? flightNotices(trip.gmail_monitor) : []
  const slackAll = (slack ?? trip?.slack)?.notices ?? []
  const inChat = new Set(trip?.chat.map(m => m.card?.card_id))
  // 승인 카드가 있는 변경은 루티가 대화에서 직접 묻는다. 처리한 변경의 결과도 대화에 남는다
  const slackNews = slackAll.filter(n => !n.resolution && !(n.card && inChat.has(n.card.card_id)))
  const review = trip?.response_review
  const mailKeys = notes.map(mailKey)
  const late = lateReview(trip)
  const [seenKeys, markSeen] = useSeen(trip?.instance_id ?? trip?.trip_id ?? '')
  const urgentAt = notes.findIndex((_, i) => !seenKeys.includes(mailKeys[i]))
  const urgent = demo ? (story?.urgent && !heard ? story.say : null) : urgentCall(trip, seenKeys)?.say ?? null
  // 서버 여행이 이미 같은 이벤트를 보여 주면 시연 소식을 되풀이하지 않는다
  const covered = !!story && !!trip?.steps.some(s => story.key.endsWith(':' + s.after_event))
    && (story.stop === undefined ? late && story.urgent && !story.ask : notices.some(n => !!n.restrict_travel === story.stop))
  const own = !demo || (r.pos > 0 && !r.apart) // 시연과 다른 저장된 여행의 업체·날씨 카드는 섞지 않는다
  const storyCard = story && !covered && !(story.urgent && heard) && (
    <section id={story.urgent ? 'urgent' : undefined} tabIndex={-1} aria-label="루티가 알려 드려요" className={`${story.urgent ? 'alert' : 'box'} scroll-mt-36 outline-none`}>
      <b className="mb-2 flex items-center gap-2 text-base">{story.urgent && <AlertMark />}{story.title}</b>
      {story.lines.map(x => <p key={x} className="mt-1 text-sm leading-relaxed">{x}</p>)}
      <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2">
        {story.ask && [true, false].map(value => {
          const action = r.actions.find(a => a.event.type === 'user_answer' && a.event.field === story.ask && a.event.value === value)
          return <button key={String(value)} type="button" disabled={!action} className="btn flex-1" onClick={() => action && r.act(action)}>{value ? '있어요' : '없어요'}</button>
        })}
        {story.to && <button type="button" className="btn-main px-5" onClick={() => go(story.to!.page)}>{story.to.label}</button>}
        {story.urgent && !story.ask && <button type="button" className="link min-h-11 text-sm" onClick={onHeard}>이번 안내 닫기</button>}
      </div>
    </section>)
  const news: Arrival[] = !trip || trip.expires_at ? [] : [
    { keys: story && storyCard ? [story.key] : [], node: storyCard },
    { keys: mailKeys, node: trip.gmail_monitor && (
      <section id={urgentAt >= 0 ? 'urgent' : undefined} tabIndex={-1} aria-label="항공사 메일" className="alert scroll-mt-36 outline-none">
        <b className="mb-3 flex items-center gap-2 text-base"><AlertMark />{notes[0] && flightHeadline(notes[0])}{notes.length > 1 && ` 외 ${notes.length - 1}건`}</b>
        <FlightNotice monitor={trip.gmail_monitor} items={trip.items} untitled />
        {urgentAt >= 0 ? <button type="button" className="btn mt-4 w-full" onClick={() => markSeen(mailKeys)}><Check size={17} aria-hidden />확인했어요</button>
          : <p className="mt-3 flex items-center gap-1 text-sm font-semibold text-sub"><Check size={15} aria-hidden />확인한 소식</p>}
      </section>) },
    ...(trip.gmail_monitor?.unverified ?? []).map(q => ({ keys: [`unverified:${q.id}`], node:
      <FlightQuestions questions={[q]} busy={busy} onAnswer={(...args) => run(() => answerFlight(...args))} /> })),
    { keys: live && weatherSpeaks(live, trip.items) ? [...live.watches.filter(w => w.advice || w.status !== 'ok').map(w => `weather:${w.item_id}`), ...(live.asks ?? []).map(id => `area:${id}`)] : [],
      node: live && <WeatherPanel key={live.trip_key} data={live} error={r.weather.error}
        items={trip.items} tz={trip.tz} busy={busy || !!r.weather.saving} onChange={r.weather.change}
        recommendation={w => <WeatherRecommendation watch={w} weather={r.weather} busy={busy} onTrip={show} />} /> },
    ...slackNews.map(n => ({ keys: [`slack:${noticeKey(n)}`], node: <Slot name={noticeKey(n)} onSlot={setSlot} /> })),
    ...(trip.vendor_replies ?? []).map(row => ({ keys: [`reply:${row.item_id}:${row.received}`], node: <GmailReplies replies={[row]} /> })),
    ...(own ? trip.items : []).filter(i => i.type === 'rental' && i.status !== 'cancelled' && i.vendor_status && i.vendor_status !== 'not_requested').map(i => ({
      keys: [`vendor:${i.id}:${i.vendor_status}`], node: <VendorReplies items={[i]} tz={trip.tz} busy={busy} onReplay={async (id, outcome) => {
        if (!(await run(() => replayReply(id, outcome)))) await getTrip().then(show, () => undefined)
      }} /> })),
    { keys: !own ? [] : trip.vendor_requests.map((v, i) => `request:${i}:${v.text}`), node: (
      <details className="box fold py-1.5">
        <summary>업체에 보낼 변경 요청 {trip.vendor_requests.length}건</summary>
        <p className="sub">아직 실제로 보내지 않았어요. 내용을 확인하고 직접 연락해 주세요.</p>
        {trip.vendor_requests.map((v, i) => <p key={i} className="mt-3 text-sm">{v.text}</p>)}
      </details>) },
    { keys: review && (!demo || covered) && review.status !== 'dismissed' ? review.entries.map(e => `review:${e.reason}`) : [], node: review && (
      <div id={late ? 'urgent' : undefined} tabIndex={-1} className={`shutter mt-4 rounded-[18px] *:mt-0 scroll-mt-36 outline-none ${closing ? 'shutter-down' : ''}`}><ChangeReview review={review} alert={late} busy={busy} onAction={async action => {
        setBusy(true)
        setError(null)
        try {
          const next = await reviewChanges(trip, action)
          if (action === 'dismiss') {
            onHeard()
            markSeen(mailKeys) // 안내를 닫으면 루티의 사이렌도 함께 내린다
            setClosing(true)
            await new Promise(done => setTimeout(done, 260))
          }
          show(next)
        } catch (e) {
          setError(reason(e))
          if (e instanceof ApiError && e.status === 412) open()
        } finally {
          setClosing(false)
          setBusy(false)
        }
      }} /></div>) },
  ]
  const arrivals = useArrivals(trip?.instance_id ?? trip?.trip_id ?? '', news, trip?.chat.length ?? 0)
  // 서버가 같은 질문을 새 카드로 다시 물으면 화면에는 한 번만 보인다. 새 메시지로도 세지 않는다
  const length = (trip?.chat ?? []).filter((_, i, all) => !askedAgain(all, i)).length
  useEffect(() => {
    const before = shown.current
    const outside = arrivals.fresh > before.news && before.trip === (trip?.instance_id ?? '') && length === before.length // 말은 그대로인데 바깥 소식이 왔다
    shown.current = { trip: trip?.instance_id ?? '', length, news: arrivals.fresh }
    if (sending || error || before.trip !== shown.current.trip) follow.current = true
    if (!follow.current) {
      if (length > before.length || outside) setUnread(true)
      return
    }
    // 긴 답변은 첫 줄부터 읽고 짧은 답변은 페이지 끝에서 멈춘다.
    if (replyAnchor.current && !sending && !error && !outside) replyAnchor.current.scrollIntoView({ block: 'start' })
    else if ((trip && (trip.chat.length > 0 || outside)) || sending || error) end.current?.scrollIntoView({ block: 'end' })
  }, [trip?.instance_id, length, arrivals.count, arrivals.fresh, sending, error, replies])
  // 소식이 대화에 놓인 뒤에 옮긴다
  useEffect(() => {
    if (!jump || !trip || !arrivals.count) return
    const timer = window.setTimeout(() => { goTo(document.getElementById('urgent')); onJumped() }, 60)
    return () => clearTimeout(timer)
  }, [jump, !!trip, arrivals.count])
  const welcome = trip && !trip.expires_at && !hasTalk(trip.chat) && !sending && !busy && !error &&
    !askBooking && !notices.length && !missing.length && !arrivals.count
  const mailStatus = !notes.length && flightStatus(trip?.gmail_monitor)
  const pose = error ? 'failed' : busy ? 'running' : waiting || urgent ? 'waiting' : 'idle'
  return (
    <PlaceNames value={trip?.items.flatMap(i => i.name ?? []) ?? []}>
      <div className="fade-in">
        <h1 className="sr-only">루티</h1>
        <dialog ref={picker} aria-label="루티 캐릭터 선택" className="fixed inset-0 m-auto w-[min(92vw,360px)] rounded-3xl bg-white p-5 text-ink shadow-xl backdrop:bg-black/40">
          <h2 className="m-0 text-center">함께할 루티를 골라 주세요</h2>
          <div className="my-3 grid grid-cols-4 gap-1">
            {(Object.keys(ROUTIE_NAMES) as RoutieSheet[]).map(id => (
              <button key={id} type="button" aria-label={ROUTIE_NAMES[id]} aria-pressed={sheet === id}
                className="grid place-items-center rounded-xl py-2 aria-pressed:bg-chosen-bg aria-pressed:ring-2 aria-pressed:ring-primary"
                onClick={() => { chooseRoutie(id); setSheet(id); picker.current?.close() }}>
                <Routie sheet={id} size={56} still />
              </button>
            ))}
          </div>
          <button type="button" className="btn w-full" onClick={() => picker.current?.close()}>닫기</button>
        </dialog>
        <dialog ref={restarting} aria-labelledby="restart-title" className="fixed inset-0 m-auto w-[min(92vw,360px)] rounded-3xl bg-white p-5 text-ink shadow-xl backdrop:bg-black/40">
          <h2 id="restart-title" className="m-0">체험을 처음부터 다시 할까요?</h2>
          <p className="sub mt-2 text-sm">나눈 대화와 바꾼 일정이 지워지고 되돌릴 수 없어요.</p>
          <div className="mt-5 flex gap-2">
            <button type="button" autoFocus className="btn flex-1" onClick={() => restarting.current?.close()}>취소</button>
            <button type="button" className="btn-main flex-1 bg-warn" onClick={() => { restarting.current?.close(); void restart() }}>지우고 다시 하기</button>
          </div>
        </dialog>
        {/* 루티는 가운데 크게. 올라간 대화가 루티 둘레로 은은하게 비친다 */}
        {trip && <div className={'sticky top-0 z-10 grid items-center gap-x-1 ' +
          (welcome ? 'grid-cols-[1fr_auto]' : 'mb-3 min-h-14 grid-cols-[1fr_auto_1fr]')}>
          <div aria-hidden="true" className="pointer-events-none absolute -inset-x-1 -top-1 -bottom-6 -z-10 bg-linear-to-b from-white/95 via-white/70 to-white/20 backdrop-blur-[2px] [mask-image:linear-gradient(black_70%,transparent)]" />
          <div>
            <span className="sr-only">{trip.label || '내 여행'}</span>
            {trip.instance_id && <TripPicker trip={trip} suggestion={suggestion} onPick={pick} onReselect={onReselect}
              onClose={() => setSuggestion('')} onList={setLabels} />}
          </div>
          {!welcome && (
            <div className="flex flex-col items-center">
              <div className="bg-[radial-gradient(ellipse_closest-side,#dcf6ef,transparent)] drop-shadow-[0_3px_3px_rgba(0,85,75,0.12)]">
                <Routie size={100} sheet={sheet} pose={pose} burstKey={replies} />
              </div>
              {nameplate}
            </div>
          )}
          <div className="flex justify-start">
            {!welcome && <SirenBubble say={urgent} onOpen={() => goTo(document.getElementById('urgent'))} />}
            {canRestart && !trip.instance_id && <button type="button" className="ml-auto min-h-11 text-[13px] font-medium text-sub" disabled={busy} onClick={() => restarting.current?.showModal()}>처음부터</button>}
          </div>
          {!trip.expires_at && headerSlot && createPortal(<ConnectionSheet key={trip.instance_id} trip={{ ...trip, slack: slack ?? trip.slack }} error={error} onUpdate={busy ? undefined : show} onBookings={() => go('bookings')}
            openNow={linking} onClosed={onLinked} needsLink={needsLink}>
            <SlackNoticeTarget.Provider value={{ target: name => slots[name] ?? null, onStatus: setSlack }}>
              <SlackPanel key={trip.instance_id} initial={trip.slack} busy={busy} onConfirm={confirm}
                onAsked={() => void getTrip().then(show, () => undefined)}
                onAction={(action, value, lookback, consent) => void run(() => controlSlack(action, value, lookback, consent))} />
            </SlackNoticeTarget.Provider>
          </ConnectionSheet>, headerSlot)}
        </div>}
        {/* mt-7: 위 고정 영역의 흐림(-bottom-6)이 글을 가리지 않는 거리 */}
        {trip?.expires_at && <p className="sub mt-7 text-center">종료된 여행이에요. {new Date(trip.expires_at).toLocaleDateString('ko-KR')}에 삭제돼요.</p>}
        {mailStatus && <p role="status" className="sub mt-7 text-center">{mailStatus}</p>}

        {!API_URL && <div className="box"><b>지금은 루티와 대화할 수 없어요</b><p className="sub">다른 화면은 그대로 볼 수 있어요.</p></div>}
        {trip && !linked && <p className="box text-sm">여기서 바꾼 내용은 다른 화면에 보이지 않을 수 있어요.</p>}

        <div role="log" aria-live="polite" aria-label="대화" className="chat-log">
          {welcome && <div className="flex min-h-[max(190px,calc(100dvh-370px))] flex-col items-center justify-center text-center">
            <div className="relative isolate">
              <div aria-hidden className="absolute -inset-x-16 -inset-y-12 -z-10 bg-[radial-gradient(ellipse_closest-side,#d8f5ed,transparent)]" />
              <Routie size={128} sheet={sheet} />
            </div>
            {nameplate}
            <p className="mt-3 text-xl font-bold tracking-tight">무엇을 도와드릴까요?</p>
            <p className="mt-1 text-sm text-sub">일정 확인부터 이동 방법까지 도와드릴게요.</p>
          </div>}
          {!trip && storyCard}{/* 서버가 아직 답하지 않아도 소식은 먼저 보인다 */}
          {trip && askBooking && (
            <>
              <div className="mt-6 text-base font-bold">이미 예약한 일정이 있나요?</div>
              <p className="sub">예약 메일이나 Slack 대화에서 찾아 드리거나, 직접 넣을 수 있어요.</p>
              {asking && !sending && (
                <div role="group" aria-label="이미 예약한 일정이 있나요?" className="mt-3 flex gap-2">
                  <button type="button" className="btn-main flex-1" onClick={onConnect}>있어요, 불러올게요</button>
                  <button type="button" className="btn flex-1" onClick={onAdd}>없어요, 직접 넣을래요</button>
                </div>
              )}
            </>
          )}
          {trip && own && !storyCard && !live?.watches.length && notices.map(w => <WeatherNotice key={w.item_id} advice={w} tz={trip.tz} />)}
          {missing.length > 0 && <p className="sub mt-4">{missing.join(', ')} 일정은 아직 예보가 없어 날씨를 확인하지 못했어요.</p>}
          {trip && <ChatLog animateLatest={replies > 0} key={trip.instance_id} chat={trip.chat} tz={trip.tz} heldAt={heldAt} busy={busy} replyAnchor={replyAnchor} notices={slackAll}
            before={at => arrivals.before(at).map(a => <div key={a.keys[0]} className="fade-in scroll-mt-36 motion-reduce:animate-none!">{a.node}</div>)}
            onExample={t => { setText(t); input.current?.focus() }}
            onConfirm={confirm} onChoose={(choice, pick) => deliver(choice, trip, false, pick)} />}
          {trip?.airport_taxi_notice && last?.text !== trip.airport_taxi_notice && <p role="status" className="my-5 text-base leading-[1.65]">{trip.airport_taxi_notice}</p>}
          {sending && <UserBubble text={sending} />}
          {API_URL && !trip && !error ? <Busy text="대화를 불러오고 있어요" /> : busy && (
            <p className="fade-in mt-6 flex items-center gap-2.5 text-sm text-sub">
              <span aria-hidden className="dots flex h-10 items-center gap-[5px] rounded-[6px_18px_18px_18px] bg-chip px-[15px]"><i /><i /><i /></span>루티가 확인하고 있어요</p>
          )}
        </div>
        {error && (
          <div role="alert" className="mt-4 rounded-2xl bg-warn-bg px-4 pt-3 text-sm">
            <p className={`text-warn ${!trip || sending ? '' : 'pb-3'}`}>{error}</p>
            {!trip ? <button type="button" className="link" onClick={open}>다시 시도</button>
              : sending && <button type="button" className="link" disabled={busy} onClick={() => deliver(sending, trip, true)}>다시 보내기</button>}
          </div>
        )}

        <div ref={end} className="h-12 scroll-mb-[calc(200px+env(safe-area-inset-bottom))]" />
      </div>
      <BottomBar page="chat" go={go} cta={API_URL && !trip?.expires_at && (
        <>
          {(showLatest || unread) && <div className="absolute inset-x-0 bottom-full mb-3 flex justify-center pointer-events-none">
            {unread
              ? <button type="button" onClick={toLatest} className="fade-in pointer-events-auto inline-flex min-h-11 items-center gap-1.5 rounded-full bg-primary pr-4 pl-3.5 text-sm font-bold text-white shadow-md">
                <ArrowDown size={18} aria-hidden />새 메시지
              </button>
              : <button type="button" aria-label="최신 대화로 이동" onClick={toLatest} className="pointer-events-auto grid size-11 place-items-center rounded-full border border-field bg-white text-icon shadow-md">
                <ArrowDown size={20} aria-hidden />
              </button>}
          </div>}
          {quick && <div role="group" aria-label="빠른 질문" className="-mt-1.5 mb-1 flex w-full min-w-0 gap-2 overflow-x-auto overscroll-x-contain py-1 pr-5 whitespace-nowrap [mask-image:linear-gradient(to_right,black_88%,transparent)] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">{quick}</div>}
          <form ref={composer} className="flex items-end gap-1 rounded-[22px] border border-[#cbdedb] bg-white py-[3px] pr-[3px] pl-4 shadow-[0_2px_8px_#15463d09] transition-shadow focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/30" onSubmit={(e: FormEvent) => { e.preventDefault(); void say(text) }}>
            <textarea ref={input} rows={1} value={text}
              onKeyDown={e => {
                if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing || e.keyCode === 229) return
                e.preventDefault()
                e.currentTarget.form?.requestSubmit()
              }} onChange={(e) => setText(e.target.value)} maxLength={500} disabled={!trip} enterKeyHint="send"
              aria-label="루티에게 보낼 말" placeholder="루티에게 물어보세요"
              className="max-h-28 min-h-9 min-w-0 flex-1 resize-none bg-transparent py-1.5 text-base leading-6 placeholder:text-mute focus-visible:outline-none [field-sizing:content]" />
            <button type="submit" aria-label="보내기" disabled={busy || !trip || !text.trim()}
              className="relative grid size-9 flex-none place-items-center rounded-full bg-primary text-white transition-colors after:absolute after:-inset-1 disabled:bg-[#eaf3f1] disabled:text-[#5f7d77]">
              <ArrowUp size={20} strokeWidth={2.4} aria-hidden />
            </button>
          </form>
        </>
      )} />
    </PlaceNames>
  )
}
