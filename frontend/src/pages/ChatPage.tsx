import { LoaderCircle, RotateCcw, SendHorizontal } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { GmailNotice } from '../components/bookings/GmailNotice'
import { ChatLog, UserBubble } from '../components/chat/ChatLog'
import { myRoutie, Routie } from '../components/chat/Routie'
import { airport } from '../components/common/labels'
import { Badge, BottomBar, type PageProps } from '../components/common/ui'
import { API_URL, ApiError, confirmCard, controlSlack, getTrip, replayReply, resetTrip, sendChat, type ChatResult, type OnboardingTrip } from '../services/api'
import { VendorReplies } from '../components/chat/VendorReplies'
import { SlackPanel } from '../components/chat/SlackPanel'
import { TripPicker } from '../components/chat/TripPicker'
import { Connections, connectionStatus } from '../components/chat/Connections'
import { chooseTrip, type TripSummary } from '../services/api'
import { otherTopic } from '../services/tripTopic'
import { WeatherPanel } from '../components/chat/WeatherPanel'
import { WeatherNotice } from '../components/common/WeatherNotice'
import { activeWeather, missingWeather, weatherNotices } from '../services/tripView'

const QUICK = ['오늘 일정에 변동 있어?', '호텔 체크인 괜찮아?', '렌터카는 어떻게 됐어?', '이동 대안 보여줘']

const reason = (e: unknown) => (e instanceof ApiError && (e.status < 500 || e.status === 503) ? e.message : '서버 응답을 받지 못했어요. 잠시 뒤 다시 시도해 주세요.')

/** 여행 비서 루티(Routie, #111). 대화 기록은 서버(trip.chat)에만 있어 새로고침해도 그대로 돌아온다 */
export function ChatPage({ r, go, askBooking, onReselect, onConnect, onAdd, onRestart }: PageProps & {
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
  const [sheet] = useState(myRoutie)
  const [replies, setReplies] = useState(0) // 답을 받을 때마다 루티가 한 번 뛴다
  const end = useRef<HTMLDivElement>(null)
  const taxiCard = useRef<HTMLDivElement>(null)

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
    if (taxiCard.current && !sending && !error) taxiCard.current.scrollIntoView({ block: 'start' })
    else if (trip?.chat.length || sending || error) end.current?.scrollIntoView({ block: 'end' })
  }, [trip, sending, error])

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
  const place = airport(r.view?.flight?.location) || '내'
  const last = trip?.chat.at(-1)
  const taxiQuestions = trip?.scenario_id === 'custom' ? [
    ...(Object.keys(trip.taxi_airports ?? {}).length ? ['공항 택시 견적 보여줘'] : []),
    ...(trip.taxi_airports ? ['장소 간 택시 견적'] : []),
    ...(trip.airport_taxi ? ['저장한 공항 택시 견적 보여줘'] : []),
    ...(trip.has_place_taxi ? ['저장한 장소 간 택시 견적 보여줘'] : []),
  ] : []
  const waiting = !!last?.card && last.role === 'assistant' // 확인 카드에 답을 기다리는 중
  const quick = API_URL && trip && !trip.expires_at && !asking && last?.card?.action.type !== 'airport_taxi' && (
    <div className="mb-2 flex w-full min-w-0 gap-2 overflow-x-auto overscroll-x-contain py-1 whitespace-nowrap [scrollbar-width:none] [&::-webkit-scrollbar]:hidden [&>button]:shrink-0" aria-label="빠른 질문" role="group">
      {lastChange?.after && !lastChange.undo && !trip.chat.at(-1)?.card && (
        <button disabled={busy} type="button" className="min-h-11 rounded-3xl border border-field px-4 text-sm font-normal"
          onClick={() => say('마지막 일정 변경 되돌리기')}>마지막 일정 변경 되돌리기</button>
      )}
      {[...taxiQuestions, ...QUICK].map((q) => (
        <button disabled={busy} key={q} type="button" onClick={() => say(q)} className="min-h-11 rounded-3xl border border-field px-4 text-sm font-normal">{q}</button>
      ))}
    </div>
  )
  return (
    <>
      <div className="fade-in">
        {/* 대화하는 동안 위에 떠 있는 루티 */}
        <div className="sticky top-0 z-10 -mx-[21px] flex flex-col items-center bg-gradient-to-b from-white from-75% to-white/0 px-[21px] pt-2 pb-3 max-[370px]:-mx-3.5">
          {trip && !trip.expires_at && trip.scenario_id !== 'custom' && (
            <button type="button" className="link absolute top-0 right-[21px] flex items-center gap-1 max-[370px]:right-3.5" disabled={busy} onClick={restart}>
              <RotateCcw size={15} aria-hidden /> 시연 초기화
            </button>
          )}
          {trip && !trip.expires_at && <Connections status={connectionStatus(trip)} trip={trip} onUpdate={busy ? undefined : show} />}
          <Routie sheet={sheet} pose={error ? 'failed' : busy ? 'running' : waiting ? 'waiting' : 'idle'} burstKey={replies} />
          <h1 className="-mt-0.5 rounded-full border border-field bg-white px-3 py-0.5 text-[13px] leading-normal tracking-normal text-primary">
            <span className="sr-only">루티 </span><span lang="en">Routie</span>
          </h1>
          {trip?.instance_id && <TripPicker trip={trip} suggestion={suggestion} busy={busy} onPick={pick} onReselect={onReselect}
            onClose={() => setSuggestion('')} onList={setLabels} />}
          {trip?.gmail_monitor && <GmailNotice compact key={trip.instance_id} monitor={trip.gmail_monitor} tripId={trip.instance_id} onUpdate={busy ? undefined : show} />}
        </div>
        <p className="sub text-center">{trip?.expires_at ? '종료된 여행이에요. ' + new Date(trip.expires_at).toLocaleDateString('ko-KR') + '에 삭제돼요.'
          : trip?.instance_id ? '선택한 여행에 대화가 저장돼요. 설정에서 이 여행의 대화만 지울 수 있어요.'
          : place + ' 여행 일정과 연결된 여행 비서예요'}</p>

        {!API_URL && <div className="box"><b>지금은 루티와 대화할 수 없어요</b><p className="sub">서버에 연결되어 있지 않아요. 다른 화면은 그대로 볼 수 있어요.</p></div>}
        {trip && !linked && <p className="box text-sm">다른 화면과 서버의 진행 단계가 달라요. 여기서 바꾼 내용은 다른 화면에 반영되지 않아요.</p>}

        <div role="log" aria-live="polite" aria-label="대화">
          {trip && <div className="box mr-8 rounded-tl-md">안녕하세요, 여행 비서 루티예요. 일정이 어떻게 됐는지 묻거나, 바꾸고 싶은 것을 말씀해 주세요. 바꾸기 전에는 꼭 확인을 받을게요.</div>}
          {trip && askBooking && (
            <>
              <div className="box mr-8 rounded-tl-md">이미 예약된 일정이 있나요?</div>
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
          {trip && <ChatLog chat={trip.chat} tz={trip.tz} heldAt={heldAt} busy={busy} taxiCard={taxiCard}
            onConfirm={confirm} onChoose={(choice, pick) => deliver(choice, trip, false, pick)} />}
          {trip?.airport_taxi_notice && last?.text !== trip.airport_taxi_notice && <p role="status" className="box mr-8 rounded-tl-md">{trip.airport_taxi_notice}</p>}
          {sending && <UserBubble text={sending} />}
          {(busy || (API_URL && !trip && !error)) && (
            <p className="sub mt-4 flex items-center gap-2"><LoaderCircle size={16} className="animate-spin" aria-hidden />
              {trip ? '확인하고 있어요' : '루티를 부르고 있어요.'}</p>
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
          items={trip.items} tz={trip.tz} busy={busy || !!r.weather.saving} onChange={r.weather.change} />}
        {trip && !trip.expires_at && <SlackPanel key={trip.instance_id} initial={trip.slack} busy={busy} onConfirm={confirm}
          onAction={(action, value, lookback, consent) => void run(() => controlSlack(action, value, lookback, consent))} />}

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
        <div ref={end} className={quick ? 'h-[60px] scroll-mb-[184px]' : 'scroll-mb-[184px]'} />
      </div>
      <BottomBar page="chat" go={go} cta={API_URL && !trip?.expires_at && (
        <>
          {quick}
          <form className="flex items-center gap-2" onSubmit={(e: FormEvent) => { e.preventDefault(); void say(text) }}>
            <input value={text} onChange={(e) => setText(e.target.value)} maxLength={500} disabled={!trip} enterKeyHint="send"
              aria-label="루티에게 보낼 말" placeholder="루티에게 물어보세요"
              className="min-h-[52px] min-w-0 flex-1 rounded-2xl border border-field bg-white px-4 text-base" />
            <button type="submit" aria-label="보내기" disabled={busy || !trip || !text.trim()}
              className="grid size-[52px] flex-none place-items-center rounded-2xl bg-primary text-white disabled:bg-[#b8c7c9]">
              <SendHorizontal size={22} aria-hidden />
            </button>
          </form>
        </>
      )} />
    </>
  )
}
