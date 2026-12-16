import { useEffect, useState } from 'react'
import { DemoPanel } from './components/common/DemoPanel'
import { airport, decisionToast } from './components/common/labels'
import { BottomBar, Busy, EmptyState, ErrorState, Header, useToast, type Page } from './components/common/ui'
import { useReplay } from './hooks/useReplay'
import { AlternativesPage } from './pages/AlternativesPage'
import { BookingsPage } from './pages/BookingsPage'
import { ChatPage } from './pages/ChatPage'
import { GmailPage } from './pages/GmailPage'
import { HomePage } from './pages/HomePage'
import { ItineraryPage } from './pages/ItineraryPage'
import { MessagesPage } from './pages/MessagesPage'
import { SettingsPage } from './pages/SettingsPage'

// 시연 모드: 주소에 ?demo가 있을 때만 시나리오 전환·기록 정보가 보인다
const demo = new URLSearchParams(window.location.search).has('demo')

export default function App() {
  const [gmail, setGmail] = useState(false)
  return gmail ? <GmailPage bookings onBack={() => setGmail(false)} />
    : <ReplayHome onGmail={() => setGmail(true)} />
}

function ReplayHome({ onGmail }: { onGmail: () => void }) {
  const r = useReplay(demo)
  const [page, setPage] = useState<Page>('home')
  const [edits, setEdits] = useState<Record<string, string>>({})
  const { toast, node: toastNode } = useToast()
  const go = (p: Page) => {
    setPage(p)
    window.scrollTo(0, 0)
  }

  // 기록을 바꾸거나 처음부터 재생하면 화면 상태를 비운다(다른 시연의 편집·선택이 섞이지 않게)
  useEffect(() => {
    setPage('home')
    setEdits({})
  }, [r.session])

  // 이벤트를 처리하면 결과를 알리고 해당 화면으로
  const arrival = r.arrival
  useEffect(() => {
    if (!arrival) return
    toast(decisionToast(arrival.log, arrival.event))
    const t = arrival.event.type
    setPage(t === 'user_approved' || t === 'user_rejected' ? 'itinerary' : 'home')
    window.scrollTo(0, 0)
  }, [arrival, toast])

  const v = r.view
  const trip = r.load.status === 'ready' ? r.load.index.trip : null
  let body
  if (page === 'bookings') body = <BookingsPage go={go} toast={toast} /> // 여행 기록과 따로 읽는다
  else if (r.load.status === 'loading') body = <Busy text="여행 정보를 불러오고 있어요" />
  else if (r.load.status === 'error') body = <ErrorState onRetry={r.retry} />
  else if (!v || !trip) body = <EmptyState />
  else if (r.busy) body = <Busy text={r.busy === 'rechecking' ? '승인 전에 최신 항공 정보를 다시 확인하고 있어요' : '새 소식이 일정에 주는 영향을 확인하고 있어요'} />
  else {
    const props = { r, trip, go, demo }
    body = page === 'itinerary' ? <ItineraryPage {...props} />
      : page === 'messages' ? <MessagesPage {...props} toast={toast} edits={edits} setEdits={setEdits} />
        : page === 'alternatives' ? <AlternativesPage key={r.session} {...props} />
          : page === 'chat' ? <ChatPage key={r.session} {...props} />
          : page === 'settings' ? <SettingsPage key={r.session} {...props} toast={toast} />
          : <HomePage {...props} />
  }
  const bare = page !== 'bookings' && (!v || !trip || r.busy) // 페이지가 그리지 않을 때도 탭은 남긴다

  return (
    <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-[21px] pb-[calc(184px+env(safe-area-inset-bottom))] min-[600px]:shadow-[0_0_55px_#173c431a] max-[370px]:px-3.5">
      {demo && <DemoPanel r={r} />}
      <button className="link" onClick={onGmail}>Gmail에서 여행 가져오기 →</button>
      {demo && <a className="link inline-block" href="?gmail">Gmail 연착 알림 열기 →</a>}
      <Header trip={`${airport(v?.flight?.location) || '내'} 여행`} onTrip={() => go('itinerary')} onSettings={trip ? () => go('settings') : undefined}
        onBookings={() => go('bookings')} />
      {r.connectionError && <p role="alert" className="box text-warn">{r.connectionError}</p>}
      {body}
      {bare && <BottomBar page={page} go={go} />}
      {toastNode}
    </main>
  )
}
