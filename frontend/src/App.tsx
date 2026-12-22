import { useEffect, useEffectEvent, useState } from 'react'
import { GmailNotice } from './components/bookings/GmailNotice'
import { DemoPanel } from './components/common/DemoPanel'
import { decisionToast } from './components/common/labels'
import { BottomBar, Busy, EmptyState, ErrorState, Header, useToast, type Page } from './components/common/ui'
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
import { API_URL, chooseTrip, getTrip, keepSlackTab, type OnboardingTrip, type TripSummary } from './services/api'
import { TripMenu } from './components/common/TripMenu'
import { personal } from './services/session'
import { loadGmail, resumeBookings, resumeLegacyId } from './services/googleAuth'
import { needsOnboarding, type Traveler } from './services/onboarding'

// 시연 모드: 주소에 ?demo가 있을 때만 시나리오 전환·기록 정보가 보인다
const params = new URLSearchParams(window.location.search)
const demo = params.has('demo')
const view = params.get('view')

export default function App() {
  useEffect(keepSlackTab, [])
  if (!demo && view !== 'routie' && view !== 'onboarding') return <FirstScreen />
  return <ReplayHome startOnboarding={!demo && view === 'onboarding'} />
}

/** 첫 화면: 서버가 아직 온보딩 전이라고 하면 취향 설정(#167)부터, 아니면 루티.
 *  서버가 자고 있거나 꺼져 있으면 오래 기다리지 않고(5초) 루티를 연다 */
function FirstScreen() {
  const [onboarding, setOnboarding] = useState(false)
  const [checked, setChecked] = useState(!API_URL)
  useEffect(() => {
    if (!API_URL) return
    let active = true
    // 새로고침해도 서버의 Gmail 세션(처음 연결부터 55분)을 이어 받는다
    const mail = personal ? loadGmail().catch(() => undefined) : undefined
    Promise.all([Promise.race([getTrip(), new Promise<null>((done) => { window.setTimeout(() => done(null), 5000) })]), mail]).then(([t]) => {
      if (!active) return
      setOnboarding(!!t && needsOnboarding(t))
      setChecked(true)
    }, () => { if (active) setChecked(true) })
    return () => { active = false }
  }, [])
  if (!checked) return <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-[21px]"><Busy text="여행 준비를 하고 있어요" /></main>
  return <ReplayHome startOnboarding={onboarding} />
}

function ReplayHome({ startOnboarding }: { startOnboarding: boolean }) {
  const r = useReplay(demo)
  // 권한이 만료돼도 예약 화면에서 재연결 여부를 직접 고를 수 있게 한다.
  const [entryPage] = useState<Page>(() => demo ? 'home' : resumeBookings() ? 'bookings' : personal && params.get('resume') === 'itinerary' ? 'itinerary' : 'chat')
  const [page, setPage] = useState<Page>(entryPage)
  const [edits, setEdits] = useState<Record<string, string>>({})
  // 온보딩(#167): 서버가 이 여행은 아직이라고 하면 취향부터 고른다. 값은 고르기 전 설정
  const [taste, setTaste] = useState<Traveler | 'checking' | null>(startOnboarding ? (API_URL ? 'checking' : {}) : demo && API_URL ? 'checking' : null)
  const [legacyId, setLegacyId] = useState(resumeLegacyId)
  const [headerSlot, setHeaderSlot] = useState<HTMLSpanElement | null>(null)
  const [menu, setMenu] = useState(false)
  const [askBooking, setAskBooking] = useState(false)
  const [filling, setFilling] = useState<'connect' | 'add' | null>(null) // 루티 탭 안에서 일정을 채우는 중: 읽을 곳 고르기·직접 추가
  const [addFrom, setAddFrom] = useState<'chat' | 'itinerary'>('chat') // 직접 추가를 연 곳: '나중에 할게요'로 돌아간다
  const { toast, node: toastNode } = useToast()
  const canLeave = () => page !== 'settings' || window.dispatchEvent(new Event('settings-leave', { cancelable: true }))
  const go = (p: Page) => {
    if (p === page || canLeave()) navigate(p)
  }
  const navigate = (p: Page) => {
    setPage(p)
    setLegacyId(undefined)
    setFilling(null)
    window.scrollTo(0, 0)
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

  // 이벤트를 처리하면 결과를 알리고 해당 화면으로
  const arrival = r.arrival
  // 후속 일정이 바뀌어도 이미 처리한 알림을 다시 띄우지 않는다.
  const notify = useEffectEvent(() => {
    if (arrival) toast(decisionToast(arrival.log, arrival.event, r.view?.openRisks.length ?? 0))
  })
  useEffect(() => {
    if (!arrival) return
    notify()
    const t = arrival.event.type
    setPage(t === 'user_approved' || t === 'user_rejected' ? 'itinerary' : 'home')
    window.scrollTo(0, 0)
  }, [arrival])

  /** 새로 만들거나 바꾼 여행이 아직 온보딩 전이면 취향부터 고른다 */
  const askTaste = (t: OnboardingTrip) => {
    if (!demo && needsOnboarding(t)) setTaste(t.traveler)
  }

  // 햄버거 메뉴에서 고른 여행으로 바꾼다. 예전 버전 여행은 예약을 다시 골라 새로 만든다
  const pickTrip = async (t: TripSummary) => {
    if (!canLeave()) return
    if (t.needs_reselection) {
      navigate('bookings')
      setLegacyId(t.id)
      return
    }
    try {
      const opened = await chooseTrip(t)
      r.sync(opened)
      navigate('home')
      askTaste(opened)
    } catch (e) {
      toast(e instanceof Error ? e.message : '여행을 열지 못했어요.')
    }
  }

  const v = r.view
  const trip = r.load.status === 'ready' ? r.load.index.trip : null
  let body
  if (page === 'bookings') body = <BookingsPage legacyId={legacyId} go={go} onCreate={(t) => { r.sync(t); askTaste(t) }} /> // 여행 기록과 따로 읽는다
  else if (r.load.status === 'loading') body = <Busy text="여행 정보를 불러오고 있어요" />
  else if (r.load.status === 'error') body = <ErrorState onRetry={r.retry} />
  else if (!v || !trip) body = <EmptyState />
  else if (r.busy) body = <Busy text={r.busy === 'rechecking' ? '승인 전에 최신 항공 정보를 다시 확인하고 있어요' : '새 소식이 일정에 주는 영향을 확인하고 있어요'} />
  else {
    const props = { r, trip, go, demo }
    body = page === 'itinerary' ? <ItineraryPage {...props} toast={toast} onAdd={() => { go('chat'); setFilling('add'); setAddFrom('itinerary') }} />
      : page === 'messages' ? <MessagesPage {...props} toast={toast} edits={edits} setEdits={setEdits} />
        : page === 'alternatives' ? <AlternativesPage key={r.session} {...props} />
          : page === 'chat' && filling === 'add' ? <AddItemPage {...props} onDone={(p) => { setAskBooking(false); go(p === 'chat' ? addFrom : p); setAddFrom('chat') }} />
          : page === 'chat' && filling === 'connect' ? <ConnectPage go={go} onGmail={() => { setAskBooking(false); go('bookings') }} />
          : page === 'chat' ? <ChatPage headerSlot={headerSlot} key={r.session} {...props} askBooking={askBooking}
            onReselect={id => { go('bookings'); setLegacyId(id) }} onConnect={() => { setFilling('connect'); window.scrollTo(0, 0) }}
            onAdd={() => { setFilling('add'); setAddFrom('chat'); window.scrollTo(0, 0) }}
            onRestart={(t) => { setAskBooking(false); setTaste(t.traveler) }} onOpenTrip={askTaste} />
          : page === 'settings' ? <SettingsPage key={r.session} {...props} toast={toast} />
          : <HomePage {...props} />
  }
  const bare = page !== 'bookings' && (!v || !trip || r.busy) // 페이지가 그리지 않을 때도 탭은 남긴다

  if (taste && trip && v) {
    return (
      <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-[21px] min-[600px]:shadow-[0_0_55px_#173c431a] max-[370px]:px-3.5">
        {taste === 'checking' ? <Busy text="여행 준비를 하고 있어요" />
          : <OnboardingPage r={r} base={taste} onDone={(saved) => {
            // 예약으로 만든 여행은 이미 일정이 있으니 예약이 있는지 묻지 않고 일정을 보여 준다
            const filled = !demo && saved?.scenario_id === 'custom' && saved.items.length > 0
            if (saved && !demo) r.sync(saved)
            setTaste(null)
            setAskBooking(!!saved && !filled)
            if (!demo) window.history.replaceState(null, '', saved && personal ? '?view=routie&resume=itinerary' : '?view=routie')
            go(filled ? 'itinerary' : saved || !demo ? 'chat' : 'home')
          }} />}
      </main>
    )
  }

  return (
    <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-[21px] pb-[calc(184px+env(safe-area-inset-bottom))] min-[600px]:shadow-[0_0_55px_#173c431a] max-[370px]:px-3.5">
      {demo && <DemoPanel r={r} />}
      <Header actionRef={setHeaderSlot} onHome={() => go('home')} onMenu={personal && API_URL ? () => setMenu(true) : undefined} onSettings={trip ? () => go('settings') : undefined}
        onBookings={() => go('bookings')} />
      {personal && !demo && page !== 'bookings' && page !== 'chat' && r.personalTrip?.gmail_monitor &&
        <GmailNotice key={r.personalTrip.instance_id} monitor={r.personalTrip.gmail_monitor}
          compact={page === 'settings'} tripId={r.personalTrip.instance_id} onUpdate={r.busy ? undefined : r.sync} />}
      {r.connectionError && <p role="alert" className="box text-warn">{r.connectionError}</p>}
      {body}
      {bare && <BottomBar page={page} go={go} />}
      {menu && <TripMenu current={r.personalTrip?.instance_id} onClose={() => setMenu(false)} onPick={pickTrip} />}
      {toastNode}
    </main>
  )
}
