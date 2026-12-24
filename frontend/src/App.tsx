import { Link2, MessageSquareText, Plus, RotateCcw, Route, SlidersHorizontal, Ticket } from 'lucide-react'
import { useEffect, useEffectEvent, useState } from 'react'
import { GmailNotice } from './components/bookings/GmailNotice'
import { DemoPanel } from './components/common/DemoPanel'
import { decisionToast } from './components/common/labels'
import { move, moveKind } from './components/common/move'
import { BottomBar, Busy, ErrorState, Header, RoutieNews, useToast, type Page } from './components/common/ui'
import { EmptyHome } from './components/home/EmptyHome'
import { useReplay } from './hooks/useReplay'
import { AddItemPage } from './pages/AddItemPage'
import { AlternativesPage } from './pages/AlternativesPage'
import { BookingsPage } from './pages/BookingsPage'
import { ChatPage } from './pages/ChatPage'
import { ConnectPage } from './pages/ConnectPage'
import { HomePage } from './pages/HomePage'
import { ItineraryPage } from './pages/ItineraryPage'
import { MessagesPage } from './pages/MessagesPage'
import { OnboardingPage } from './pages/OnboardingPage'
import { SettingsPage } from './pages/SettingsPage'
import { API_URL, chooseTrip, deleteTrip, getTrip, keepSlackTab, listTrips, type OnboardingTrip, type SlackStatus, type TripSummary } from './services/api'
import { ConnectHint, useConnectHint } from './components/chat/ConnectHint'
import { RoutieCall, useFlash, useOutsideCall } from './components/chat/RoutieCall'
import { demoNews } from './services/news'
import { TripMenu } from './components/common/TripMenu'
import { personal } from './services/session'
import { loadGmail, resumeBookings, resumeLegacyId } from './services/googleAuth'
import { needsOnboarding, type Traveler } from './services/onboarding'
import { clearPeriod, type TripPeriod } from './services/tripPeriod'
import type { ServerTrip } from './types/records'

// 시연 모드: 주소에 ?demo가 있을 때만 시나리오 전환·기록 정보가 보인다
const params = new URLSearchParams(window.location.search)
const demo = params.has('demo')
const opened = Date.now() // 같은 시연 소식도 화면을 새로 열면 새 소식으로 다룬다
const view = params.get('view')

export default function App() {
  useEffect(keepSlackTab, [])
  if (!demo && view !== 'onboarding' && (view !== 'routie' || personal)) return <FirstScreen known={view === 'routie'} />
  return <ReplayHome startOnboarding={!demo && view === 'onboarding'} />
}

const summary = (t: ServerTrip): TripSummary =>
  ({ id: t.instance_id ?? '', label: t.label ?? null, scenario_id: t.scenario_id, finished_at: null })

/** 첫 화면: 서버가 아직 온보딩 전이라고 하면 취향 설정(#167)부터, 아니면 루티.
 *  서버가 자고 있거나 꺼져 있으면 오래 기다리지 않고(5초) 루티를 연다 */
function FirstScreen({ known }: { known: boolean }) { // known: 온보딩을 마치고 루티를 바로 연 주소
  const [onboarding, setOnboarding] = useState(false)
  const [checked, setChecked] = useState(!API_URL)
  useEffect(() => {
    if (!API_URL) return
    let active = true
    // 새로고침해도 서버의 Gmail 세션(처음 연결부터 55분)을 이어 받는다
    const mail = personal ? loadGmail().catch(() => undefined) : undefined
    Promise.all([known ? null : Promise.race([getTrip(), new Promise<null>((done) => { window.setTimeout(() => done(null), 5000) })]), mail]).then(([t]) => {
      if (!active) return
      setOnboarding(!!t && needsOnboarding(t))
      setChecked(true)
    }, () => { if (active) setChecked(true) })
    return () => { active = false }
  }, [known])
  if (!checked) return <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-[21px]"><Busy text="여행 준비를 하고 있어요" /></main>
  return <ReplayHome startOnboarding={onboarding} />
}

interface Origin { trip: TripSummary; page: Page; made?: TripSummary }

function ReplayHome({ startOnboarding }: { startOnboarding: boolean }) {
  const r = useReplay(demo)
  // 권한이 만료돼도 예약 화면에서 재연결 여부를 직접 고를 수 있게 한다.
  const [entryPage] = useState<Page>(() => demo ? 'home' : resumeBookings() ? 'bookings' : personal && params.get('resume') === 'itinerary' ? 'itinerary' : 'chat')
  const [page, setPage] = useState<Page>(entryPage)
  const [edits, setEdits] = useState<Record<string, string>>({})
  // 온보딩(#167): 서버가 이 여행은 아직이라고 하면 취향부터 고른다. 값은 고르기 전 설정
  const [taste, setTaste] = useState<Traveler | 'checking' | null>(startOnboarding ? (API_URL ? 'checking' : {}) : demo && API_URL ? 'checking' : null)
  // 취향 첫 화면에서 돌아갈 여행과 화면. made: 방금 만들어서, 돌아갈 때 지울 여행
  const [origin, setOrigin] = useState<Origin | null>(null)
  const [again, setAgain] = useState(false) // 온보딩을 했던 계정의 새 여행: 취향만 고르고 루티는 다시 묻지 않는다
  const [legacyId, setLegacyId] = useState(resumeLegacyId)
  const [headerSlot, setHeaderSlot] = useState<HTMLSpanElement | null>(null)
  const [menu, setMenu] = useState(false)
  const [linking, setLinking] = useState<Page | null>(null) // 연결 관리를 연 화면. 닫으면 그 화면으로 돌아간다
  const [restartAsked, setRestartAsked] = useState(false)
  const [askBooking, setAskBooking] = useState(false)
  const [opening, setOpening] = useState(false) // 메뉴에서 고른 여행을 서버에서 여는 중
  const [filling, setFilling] = useState<'connect' | 'add' | null>(null) // 루티 탭 안에서 일정을 채우는 중: 읽을 곳 고르기·직접 추가
  const [addFrom, setAddFrom] = useState<'chat' | 'itinerary'>('chat') // 직접 추가를 연 곳: '나중에 할게요'로 돌아간다
  const { toast, node: toastNode } = useToast()
  const canLeave = () => page !== 'settings' || window.dispatchEvent(new Event('settings-leave', { cancelable: true }))
  const screen = page === 'chat' && filling ? filling : page
  /** 화면을 옮긴다. fill: 루티 탭 안의 일정 채우기 화면, also: 새 화면과 함께 바꿀 상태, made: 만든 여행이 떠오른다 */
  const go = (p: Page, { fill = null, also, made }: { fill?: typeof filling; also?: () => void; made?: boolean } = {}) => {
    if (p !== page && !canLeave()) return
    move(made ? 'rise' : moveKind(screen, fill ?? p), () => {
      navigate(p)
      setFilling(fill)
      also?.()
    })
  }
  const navigate = (p: Page) => {
    setPage(p)
    setLegacyId(undefined)
    setFilling(null)
    setLinking(null)
    window.scrollTo(0, 0)
  }
  // 연결 시트는 감지 상태를 이어받는 루티 화면이 갖고 있어 그 위에 띄운다
  const openConnections = () => {
    if (!canLeave()) return
    navigate('chat')
    setLinking(page)
  }

  // 기록을 바꾸거나 처음부터 재생하면 화면 상태를 비운다(다른 시연의 편집·선택이 섞이지 않게)
  useEffect(() => {
    setPage(entryPage)
    setEdits({})
  }, [entryPage, r.session])

  useEffect(() => { setEdits({}) }, [r.personalTrip?.instance_id])

  const [resumed, setResumed] = useState<OnboardingTrip | null>(null) // 온보딩을 끝낸 여행을 다시 열었음

  // 서버가 자고 있거나 꺼져 있으면 오래 기다리지 않고 온보딩 없이 연다
  useEffect(() => {
    if (!API_URL) return
    let active = true
    const tripRequest = startOnboarding ? getTrip() : Promise.race([
      getTrip(),
      new Promise<null>((done) => { window.setTimeout(() => done(null), 5000) }),
    ])
    // 기다리는 사이 다른 여행을 열어 뜬 온보딩은 닫지 않는다
    const checked = (next: Traveler | null) => setTaste((now) => now === 'checking' ? next : now)
    tripRequest.then((t) => {
      if (!active) return
      if (startOnboarding) setTaste(t?.traveler ?? {})
      else if (t && needsOnboarding(t)) setTaste(t.traveler)
      else checked(null)
      // 새 여행을 만들다 새로고침해도 다른 여행으로 돌아갈 수 있다
      if (personal && !demo && t && needsOnboarding(t)) listTrips().then((rows) => {
        const other = rows.find((row) => row.id !== t.instance_id && !row.finished_at && !row.needs_reselection)
        const empty = t.scenario_id === 'custom' && !t.items.length && !t.chat.length
        if (active && other) setOrigin({ trip: other, page: 'home', made: empty ? summary(t) : undefined })
      }, () => undefined)
      if (t?.onboarded && !demo) setResumed(t)
    }, () => {
      if (active) checked(startOnboarding ? {} : null)
    })
    return () => { active = false }
  }, [startOnboarding])
  // 새로고침해도 취향을 반영한 추천을 이어서 보여 준다(안 맞추면 승인할 때 서버가 초기화된다)
  useEffect(() => {
    if (!resumed || !r.run) return
    r.sync(resumed)
    setResumed(null)
  }, [resumed, r.run, r.sync])

  // 루티가 먼저 거는 말: 시연은 화면의 기록에서, 내 여행은 서버가 준 소식에서
  const [heard, setHeard] = useState<string[]>([]) // 닫았거나 루티 화면에서 본 시연 소식
  const [jump, setJump] = useState(false) // 말풍선을 눌러 들어가면 그 소식으로 옮긴다
  const told = demo && !r.busy && r.run && r.view ? demoNews(r.run, r.pos, r.view) : null
  const story = told && { ...told, key: `demo:${opened}:${r.session}:${told.key}` }
  const hear = (key: string) => setHeard(old => old.includes(key) ? old : [...old, key])
  const outside = useOutsideCall(demo ? null : r.personalTrip as OnboardingTrip | null, r.weather.data, page === 'chat' && !filling)
  const call = story ? (heard.includes(story.key) ? null : story) : outside
  const flash = useFlash(page === 'chat' ? null : call)
  useEffect(() => { if (page === 'chat' && story && !story.urgent) hear(story.key) }, [page, story?.key, story?.urgent])

  // 이벤트를 처리하면 결과를 알리고 해당 화면으로
  const arrival = r.arrival
  // 후속 일정이 바뀌어도 이미 처리한 알림을 다시 띄우지 않는다.
  const notify = useEffectEvent(() => {
    if (arrival && !(story && arrival.event.source !== 'user')) toast(decisionToast(arrival.log, arrival.event, r.view?.openRisks.length ?? 0))
  })
  useEffect(() => {
    if (!arrival) return
    notify()
    const t = arrival.event.type
    setPage(t === 'user_approved' || t === 'user_rejected' ? 'itinerary' : 'home')
    window.scrollTo(0, 0)
  }, [arrival])

  /** 새로 만든 여행(made)이나 아직 온보딩을 안 한 계정이면 취향부터 고른다 */
  const askTaste = (t: OnboardingTrip, made: boolean, from: Origin | null = null) => {
    const first = needsOnboarding(t)
    if (demo || !made && !first) return
    setAgain(!first)
    setTaste(t.traveler)
    setOrigin(from)
  }

  /** 취향을 고르지 않고 보던 여행으로 돌아간다. 이름만 붙인 새 여행은 남기지 않는다 */
  const leaveTaste = async () => {
    if (!origin) return
    const answers = taste
    setTaste('checking')
    try {
      r.sync(await chooseTrip(origin.trip))
    } catch (e) {
      setTaste(answers)
      toast(e instanceof Error ? e.message : '여행을 열지 못했어요.')
      return
    }
    navigate(origin.page)
    setOrigin(null)
    setTaste(null)
    setAskBooking(false)
    if (!origin.made) return
    clearPeriod() // 지우는 여행의 기간으로 예약을 찾지 않는다
    await deleteTrip(origin.made).catch(() => toast('만들던 여행이 목록에 남았어요. 메뉴에서 삭제해 주세요.'))
  }

  // 햄버거 메뉴에서 고른 여행으로 바꾼다. 예전 버전 여행은 예약을 다시 골라 새로 만든다
  const pickTrip = async (t: TripSummary | string, period?: TripPeriod) => {
    if (!canLeave()) return
    if (typeof t !== 'string' && t.needs_reselection) {
      navigate('bookings')
      setLegacyId(t.id)
      return
    }
    setOpening(true)
    try {
      const before = r.personalTrip
      const opened = await chooseTrip(t, period)
      r.sync(opened)
      navigate(typeof t === 'string' ? 'chat' : 'home')
      setAskBooking(typeof t === 'string') // 새 여행은 비어 있으니 예약이 있는지부터 묻는다
      askTaste(opened, typeof t === 'string', before && { trip: summary(before), page, made: typeof t === 'string' ? summary(opened) : undefined })
    } catch (e) {
      toast(e instanceof Error ? e.message : '여행을 열지 못했어요.')
    } finally { setOpening(false) }
  }

  /** 보고 있던 여행을 지웠으면 이어서 연 여행으로 옮기고 true */
  const removeTrip = async (t: TripSummary) => {
    const next = await deleteTrip(t)
    if (!next) return false
    r.sync(next)
    navigate('home')
    askTaste(next, false)
    toast('여행을 삭제했어요.')
    return true
  }

  // Slack을 쓸 수 있는지는 루티 화면이 감지 상태를 읽어야 안다. 읽은 뒤에는 다른 화면에서도 기억한다
  const [slack, setSlack] = useState<{ id?: string; status?: SlackStatus }>({})
  const mine = r.personalTrip as OnboardingTrip | null
  const slackHere = mine && slack.id === mine.instance_id ? slack.status : undefined
  const { hint, missing } = useConnectHint(personal && !!API_URL && !demo ? mine && { ...mine, slack: slackHere ?? mine.slack } : null)
  const v = r.view
  const trip = r.load.status === 'ready' ? r.load.index.trip : null
  // 온보딩만 마치고 일정을 하나도 넣지 않은 여행: '예정대로'라고 하지 않고 여행 등록부터 권한다
  const emptyHome = page === 'home' && !demo && !!API_URL && !!mine && mine.scenario_id === 'custom' && !mine.items.length
  let body
  if (opening) body = <Busy text="여행을 열고 있어요" />
  else if (page === 'bookings') body = <BookingsPage legacyId={legacyId} go={go} onCreate={(t) => {
    // 빈 여행이나 예제에서 만들었으면 거기서 고른 취향을 서버가 이어 준다(api._preparing). 예전 여행을 다시 만들 때도 묻지 않는다
    const before = r.personalTrip
    r.sync(t)
    askTaste(t, !legacyId && before?.scenario_id === 'custom' && before.items.length > 0)
    go('itinerary', { made: true }) // 만든 여행은 지도·시간 순으로 바로 본다
  }} onAdd={r.view ? () => go('chat', { fill: 'add' }) : undefined} /> // 여행 기록과 따로 읽는다
  else if (r.load.status === 'loading') body = <Busy text="여행 정보를 불러오고 있어요" />
  else if (r.load.status === 'error') body = <ErrorState onRetry={r.retry} />
  else if (!v || !trip) body = <EmptyHome page={page} go={go} onCreate={API_URL ? () => go('bookings') : undefined} />
  else if (r.busy) body = <Busy text={r.busy === 'rechecking' ? '최신 항공 정보를 확인하고 있어요' : '바뀐 소식을 일정에 맞춰 보고 있어요'} />
  else {
    const props = { r, trip, go, demo }
    body = page === 'itinerary' ? <ItineraryPage {...props} toast={toast} onAdd={() => go('chat', { fill: 'add', also: () => setAddFrom('itinerary') })} />
      : page === 'messages' ? <MessagesPage {...props} toast={toast} edits={edits} setEdits={setEdits} />
        : page === 'alternatives' ? <AlternativesPage key={r.session} {...props} />
          : page === 'chat' && filling === 'add' ? <AddItemPage {...props} from={addFrom} onDone={(p) => { setAskBooking(false); go(p === 'chat' ? addFrom : p, { also: () => setAddFrom('chat') }) }} />
          : page === 'chat' && filling === 'connect' ? <ConnectPage go={go} onGmail={() => { setAskBooking(false); go('bookings') }}
            onSlack={() => { setAskBooking(false); go('chat', { also: () => setLinking('chat') }) }} />
          : page === 'chat' ? <ChatPage headerSlot={headerSlot} key={r.session} {...props} story={story} heard={!!story && heard.includes(story.key)} onHeard={() => { if (story) hear(story.key) }} jump={jump} onJumped={() => setJump(false)} askBooking={askBooking} linking={!!linking}
            needsLink={missing} onSlack={setSlack} onLinked={() => { const back = linking; setLinking(null); if (back && back !== 'chat') navigate(back) }}
            onReselect={id => go('bookings', { also: () => setLegacyId(id) })} onConnect={() => go('chat', { fill: 'connect' })}
            onAdd={() => go('chat', { fill: 'add', also: () => setAddFrom('chat') })}
            restartAsked={restartAsked} onRestartAsked={() => setRestartAsked(false)}
            onRestart={(t) => { setAskBooking(false); setOrigin(null); setAgain(false); setTaste(t.traveler) }}
            onOpenTrip={(t, from, made) => askTaste(t, made, { trip: summary(from), page: 'chat' })} />
          : page === 'settings' ? <SettingsPage key={r.session} {...props} toast={toast} />
          : emptyHome ? <EmptyHome go={go} onCreate={() => go('chat', { fill: 'connect' })}
            onAdd={() => go('chat', { fill: 'add', also: () => setAddFrom('itinerary') })} />
          : <HomePage {...props} />
  }
  const bare = opening || page !== 'bookings' && (r.load.status !== 'ready' || (v && r.busy)) // 페이지가 그리지 않을 때도 탭은 남긴다

  if (taste && trip && v) {
    return (
      <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-[21px] min-[600px]:shadow-[0_0_40px_#16252b0f] max-[370px]:px-3.5">
        {taste === 'checking' ? <Busy text="여행 준비를 하고 있어요" />
          : <OnboardingPage r={r} base={taste} again={again} onBack={origin ? leaveTaste : undefined} onDone={(saved) => {
            // 예약으로 만든 여행은 이미 일정이 있으니 예약이 있는지 묻지 않고 일정을 보여 준다
            const filled = !demo && saved?.scenario_id === 'custom' && saved.items.length > 0
            if (saved && !demo) r.sync(saved)
            setTaste(null)
            setOrigin(null)
            setAskBooking(!!saved && !filled)
            if (!demo) window.history.replaceState(null, '', saved && personal ? '?view=routie&resume=itinerary' : '?view=routie')
            go(filled ? 'itinerary' : saved || !demo ? 'chat' : 'home')
          }} />}
        {toastNode}
      </main>
    )
  }

  return (
    <RoutieNews value={{ mark: call ? call.urgent ? 'urgent' : 'new' : undefined,
      bubble: call && flash && <RoutieCall key={call.key} call={call} onOpen={() => { setJump(call.urgent); go('chat') }} /> }}>
    <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-[21px] pb-[max(184px+env(safe-area-inset-bottom),var(--bar,0px)+24px)] min-[600px]:shadow-[0_0_40px_#16252b0f] max-[370px]:px-3.5">
      <p role="status" className="sr-only">{call && page !== 'chat' && `루티 소식. ${call.say.join(' ')}`}</p>
      {demo && <DemoPanel r={r} />}
      <Header actionRef={setHeaderSlot} onHome={() => go('home')} onMenu={() => setMenu(true)}
        onConnections={API_URL && trip && v && !demo && (page !== 'chat' || filling) ? openConnections : undefined} alert={missing} />
      {/* 화면을 옮길 때 움직이는 부분. 흰 바탕이 양옆 여백까지 덮어야 겹쳐 지나갈 때 비치지 않는다 */}
      <div className="page -mx-[21px] bg-white px-[21px] max-[370px]:-mx-3.5 max-[370px]:px-3.5">
      {personal && !demo && page !== 'bookings' && (page !== 'chat' || filling) && r.personalTrip?.gmail_monitor &&
        <GmailNotice key={r.personalTrip.instance_id} monitor={r.personalTrip.gmail_monitor}
          compact quiet tripId={r.personalTrip.instance_id} onUpdate={r.busy ? undefined : r.sync} />}
      {/* 끊긴 Gmail은 홈에서 위 안내가 이미 알린다 */}
      {hint && trip && v && !filling && !emptyHome && (page === 'chat' || (page === 'home' && hint.kind !== 'broken')) && <ConnectHint hint={hint} onOpen={openConnections} />}
      {r.connectionError && <p role="alert" className="mb-3 rounded-2xl bg-warn-bg px-4 py-3 text-sm text-warn">{r.connectionError}</p>}
      {body}
      </div>
      {bare && <BottomBar page={page} go={go} />}
      {menu && <TripMenu current={r.personalTrip?.instance_id} trips={personal && !!API_URL} onClose={() => setMenu(false)} onPick={pickTrip} onDelete={removeTrip}
        links={[
          { icon: Ticket, label: '예약 불러오기', onClick: () => go('bookings') },
          ...(API_URL && trip && v && !demo ? [{ icon: Plus, label: '일정 직접 추가', onClick: () => go('chat', { fill: 'add', also: () => setAddFrom(page === 'chat' ? 'chat' : 'itinerary') }) }] : []),
          ...(v?.offer ? [{ icon: Route, label: '이동 방법 비교', onClick: () => go('alternatives') }] : []),
          ...(v?.offer?.drafts.length ? [{ icon: MessageSquareText, label: '보낼 연락 문구', onClick: () => go('messages') }] : []),
          ...(API_URL && trip && v && !demo ? [{ icon: Link2, label: 'Gmail·Slack 연결', onClick: openConnections }] : []),
          ...(trip ? [{ icon: SlidersHorizontal, label: '여행 설정', onClick: () => go('settings') }] : []),
          ...(API_URL && r.personalTrip && r.personalTrip.scenario_id !== 'custom' && !r.personalTrip.expires_at
            ? [{ icon: RotateCcw, label: '체험 처음부터 다시 하기', onClick: () => { if (!canLeave()) return; navigate('chat'); setRestartAsked(true) } }] : []),
        ]} />}
      {toastNode}
    </main>
    </RoutieNews>
  )
}
