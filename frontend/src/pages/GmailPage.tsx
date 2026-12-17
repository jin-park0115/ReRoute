import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Mail, RefreshCw } from 'lucide-react'
import { airport, iconFor } from '../components/common/labels'
import { BottomBar, Header, Line, type Page } from '../components/common/ui'
import { AirportCheck, type AirportResult } from '../components/flight/AirportCheck'
import { FlightHero } from '../components/flight/FlightHero'
import { API_URL } from '../services/api'
import { dayKey, dayLabel, hhmm } from '../services/tripView'

const draftLabels = {
  schedule_diff: '변경 일정표', vendor_request: '렌터카 픽업 변경 요청',
  late_notice: '친구 지각 안내', hotel_notice: '호텔 체크인 문의',
}
type DraftKind = keyof typeof draftLabels
type Delivery = {
  proposal_id: string; kind: DraftKind; channel: 'email' | 'sms'; recipient: string; at: string
}
type Followup = {
  label: string; status: string; deadline: string; pickup?: string; reason?: string
}
type Update = {
  drafts: { kind: DraftKind; text: string }[]
  flight: string
  before: string
  after: string
  risks: string[]
  decision: string
  reason: string
  selection?: string
  card: { id: string; label: string; detail: string; cost: number } | null
}
type Action = 'approve' | 'reject'
type Booking = { flight: string; departure_airport: string; location: string; depart: string; arrive: string }
type Inbox = { airport_risks?: string[]; airport_check?: AirportResult; latest: Update | null; deliveries: Delivery[]; followup: Followup | null; booking?: Booking | null }
type Itinerary = {
  outbound: Booking; inbound: Booking
  items: { kind: 'rental' | 'hotel' | 'restaurant'; name: string; detail: string; at: string; end: string | null; notices: string[] }[]
}
type PublicFlight = { itinerary?: Itinerary; arrival_source?: 'kac'; airport_check?: AirportResult; booking: Booking | null; arrival: string | null }
const GMAIL_TZ = 'Asia/Seoul'

export function MailItinerary({ itinerary }: { itinerary: Itinerary }) {
  const { outbound, inbound, items } = itinerary
  const rows = [
    { at: outbound.depart, title: `김포 → 제주 · ${outbound.flight}`, kind: 'flight', detail: `${hhmm(outbound.arrive, GMAIL_TZ)} 도착 예정`, notices: [] },
    { at: inbound.depart, title: `제주 → 김포 · ${inbound.flight}`, kind: 'flight', detail: `${hhmm(inbound.arrive, GMAIL_TZ)} 도착 예정`, notices: [] },
    ...items.flatMap(item => {
      const action = { rental: '렌터카 픽업', hotel: '숙소 체크인', restaurant: '스시 오마카세 런치' }[item.kind]
      const row = { at: item.at, title: action, detail: [item.name, item.detail].filter(Boolean).join(' · '), kind: item.kind === 'restaurant' ? 'appointment' : item.kind, notices: item.notices }
      return item.end ? [row, { ...row, at: item.end, title: item.kind === 'rental' ? '렌터카 반납' : '숙소 체크아웃', notices: [] }] : [row]
    }),
  ].sort((a, b) => Date.parse(a.at) - Date.parse(b.at))

  return [0, 1, 2].map(day => {
    const date = new Date(Date.parse(outbound.depart) + day * 86_400_000).toISOString()
    const key = dayKey(date, GMAIL_TZ)
    return <section key={day} aria-label={`${day + 1}일차`}>
      <h2 className="mt-6 mb-2">{day + 1}일차 · {dayLabel(date, GMAIL_TZ)}</h2>
      {rows.filter(row => row.at.slice(0, 10) === key).map(row => <div key={row.title + row.at}>
        <Line icon={iconFor(row.kind)} time={hhmm(row.at, GMAIL_TZ)} title={row.title} detail={row.detail} />
        {row.notices.length > 0 && <details className="ml-14 mb-3 text-sm text-sub">
          <summary>메일 이용 안내</summary>
          <ul className="my-2 space-y-1">{row.notices.map(notice => <li key={notice}>{notice}</li>)}</ul>
        </details>}
      </div>)}
    </section>
  })
}

function DeliveryHistory({ deliveries, followup }: Pick<Inbox, 'deliveries' | 'followup'>) {
  return <>
    {followup && <div className={`box ${followup.status === 'confirmed' ? 'bg-ok-bg' : ''}`}>
      <span className="text-sm font-bold text-sub">렌터카 픽업</span>
      <h2 className="mt-1">{followup.label}</h2>
      {followup.status === 'waiting' && <p>회신 마감 · {followup.deadline.slice(5, 16).replace('T', ' ')} (한국 시간)</p>}
      {followup.pickup && <strong>{followup.pickup.slice(5, 16).replace('T', ' ')} 픽업</strong>}
      {followup.reason && <p className="sub">{followup.reason}</p>}
    </div>}
    {deliveries.length > 0 && <>
      <h2>가상 발송 기록 · {deliveries.length}건</h2>
      <p className="sub">실제 메일과 문자는 보내지 않았어요.</p>
      <ul>{deliveries.map(row => <li key={row.proposal_id + row.kind} className="border-b border-line py-3">
        <span className="badge neutral mr-2">{row.channel === 'email' ? '메일' : '문자'}</span>
        <b>{draftLabels[row.kind]}</b>
        <p className="sub">{row.recipient} · {new Date(row.at).toLocaleString('ko-KR')}</p>
      </li>)}</ul>
    </>}
  </>
}

export function GmailPage({ bookings = false, home = false, onBack, onRoutie, onboardingHref }: {
  bookings?: boolean
  home?: boolean
  onBack?: () => void
  onRoutie?: () => void
  onboardingHref?: string
}) {
  const [key, setKey] = useState('')
  const [connected, setConnected] = useState(false)
  const [inbox, setInbox] = useState<Inbox | null>(null)
  const [publicFlight, setPublicFlight] = useState<PublicFlight | null>(null)
  const latest = inbox?.latest
  const [checked, setChecked] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [page, setPage] = useState<Page>('home')
  const active = useRef<AbortController | null>(null)

  async function sync(action?: Action, refresh = false) {
    if (active.current || !API_URL || (!home && !key)) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    const timeout = window.setTimeout(() => controller.abort(), 60000)
    try {
      const query = new URLSearchParams({ bookings: String(bookings), refresh: String(refresh) })
      const response = await (home
        ? fetch(API_URL + '/gmail/public-flight', { signal: controller.signal, redirect: 'error' })
        : fetch(API_URL + '/gmail/sync?' + query, {
        method: 'POST', signal: controller.signal, redirect: 'error',
        headers: { 'Content-Type': 'application/json', 'X-Gmail-Key': key },
        body: action ? JSON.stringify({ action, proposal_id: latest?.card?.id }) : undefined,
      }))
      const data = await response.json()
      if (active.current !== controller) return
      if (!response.ok) {
        if (response.status === 403) {
          setConnected(false)
          setInbox(null)
          setKey('')
        }
        if (response.status === 409) setInbox(null)
        setError(typeof data.detail === 'string' ? data.detail : '요청을 처리할 수 없어요.')
        return
      }
      setError('')
      setConnected(true)
      if (home) setPublicFlight(data)
      else setInbox(data)
      setChecked(new Date().toLocaleTimeString('ko-KR'))
    } catch {
      if (active.current === controller) {
        setError('서버 응답을 확인하지 못했어요. 잠시 뒤 다시 확인해 주세요.')
      }
    } finally {
      window.clearTimeout(timeout)
      if (active.current === controller) {
        active.current = null
        setBusy(false)
      }
    }
  }

  useEffect(() => {
    if (!home && !connected) return
    const timer = window.setInterval(() => {
      if (!document.hidden) void sync()
    }, 30000)
    return () => window.clearInterval(timer)
  }, [connected, key, home])

  useEffect(() => () => {
    const controller = active.current
    active.current = null
    controller?.abort()
  }, [])

  useEffect(() => {
    if (home) void sync()
  }, [home])

  function disconnect() {
    const controller = active.current
    active.current = null
    controller?.abort()
    setConnected(false)
    setBusy(false)
    setKey('')
    setInbox(null)
    setChecked('')
    setError('')
    setPage('home')
  }

  const connectionForm = (intro: string, keyLabel: string, submitLabel: string) => (
    <form className="box" onSubmit={e => { e.preventDefault(); void sync() }}>
      <p className="mb-5">{intro}</p>
      <label className="font-bold">{keyLabel}
        <input type="password" autoComplete="off" required disabled={busy} value={key}
          onChange={e => setKey(e.target.value)} className="my-3 block w-full rounded-xl border border-field bg-white p-3" />
      </label>
      <button className="primary" disabled={busy || !key.trim() || !API_URL}>{busy ? '메일 확인 중…' : submitLabel}</button>
      {!API_URL && <p className="sub mt-3">Gmail 서버 주소가 설정되지 않았어요.</p>}
    </form>
  )

  if (home) {
    const itinerary = publicFlight?.itinerary
    const booking = publicFlight?.booking
    const check = publicFlight?.airport_check
    const cancelled = check?.mail_cancelled || check?.status === 'cancelled'
    const changedArrival = publicFlight?.arrival
    const arrival = changedArrival && Number.isFinite(Date.parse(changedArrival)) ? changedArrival : booking?.arrive
    const changed = !!booking && arrival !== booking.arrive
    const destination = airport(booking?.location)
    const go = (next: Page) => {
      if (next === 'chat' && onRoutie) {
        onRoutie()
        return
      }
      setPage(next)
      window.scrollTo(0, 0)
    }

    return (
      <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-[21px] pb-[calc(110px+env(safe-area-inset-bottom))] max-[370px]:px-3.5">
        <Header trip={destination ? `${destination} 여행` : '내 여행'} onTrip={() => go('itinerary')} />
        <div className="mb-4 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <span className="sub">Gmail 테스트 항공편{checked && ` · ${checked} 확인`}</span>
          <button className="link" type="button" disabled={busy || !API_URL} onClick={() => void sync()}>새로고침</button>
        </div>
        {itinerary && <p className="sub mb-3">제주 2박 3일 · Gmail 테스트 예약</p>}
        {onboardingHref && <a className="link mb-4 inline-flex min-h-11 items-center" href={onboardingHref}>여행 취향 설정</a>}
        {error && <p role="alert" className="mb-4 text-warn">{error}</p>}
        {!booking || !arrival ? <>
          <h1>{page === 'itinerary' ? '내 일정' : '항공편 일정'}</h1>
          {!error && <p className="sub mt-2">{!API_URL ? 'Gmail 서버 주소가 설정되지 않았어요.'
            : publicFlight ? '아직 받은 테스트 항공권이 없어요.' : '항공편을 불러오고 있어요.'}</p>}
        </> : <>
          <div aria-live="polite">
            <h1>{page === 'itinerary' ? '내 일정' : cancelled ? '결항 안내를 확인해 주세요' : changed ? '항공편 도착 시각이 바뀌었어요' : '항공편을 가져왔어요'}</h1>
            <p className="sub mt-2">{airport(booking.departure_airport)} → {destination} · {cancelled ? '기존 예약' : changed && publicFlight?.arrival_source === 'kac' ? '공항 운항정보' : changed ? 'Gmail 운항 변경 메일' : 'Gmail 예약 메일'}</p>
            {page === 'home' && !cancelled && <FlightHero scheduledLabel="예약 메일 기준" v={{
              flight: { id: 'gmail-flight', type: 'flight', status: 'booked', flight: booking.flight,
                location: booking.location, arrive: booking.arrive },
              arrival, openRisks: [], tz: GMAIL_TZ,
            }} />}
          </div>
          <AirportCheck result={check} />
          {itinerary ? <MailItinerary itinerary={itinerary} /> : <section aria-label="항공편 일정">
            {page === 'home' && <h2>항공편 일정</h2>}
            <Line icon={iconFor('flight')} time={hhmm(booking.depart, GMAIL_TZ)}
              title={`${airport(booking.departure_airport)} 출발`} detail={dayLabel(booking.depart, GMAIL_TZ)} />
            <Line icon={iconFor('flight')} time={hhmm(cancelled ? booking.arrive : arrival, GMAIL_TZ)}
              title={`${destination} 도착`} detail={dayLabel(cancelled ? booking.arrive : arrival, GMAIL_TZ)}
              badge={cancelled ? { text: '결항 안내', tone: 'warn' } : changed ? { text: '시각 변경', tone: 'warn' } : undefined} />
          </section>}
        </>}
        <BottomBar page={page} go={go} showChat={!!onRoutie} />
      </main>
    )
  }

  const review = inbox?.airport_check
  const needsCheck = review && ['conflict', 'unconfirmed', 'unavailable', 'checking', 'pending'].includes(review.state)
  const card = latest?.card
  return (
    <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-6 pb-12">
      <header className="flex items-center justify-between border-b border-line py-3">
        {onBack ? <button className="link" onClick={onBack}>← ReRoute</button>
          : <a href="/" className="font-bold text-primary">← ReRoute</a>}
        {connected && <button className="link" onClick={disconnect}>확인 종료</button>}
      </header>
      <p className="mt-7 mb-2 flex items-center gap-2 text-sm font-bold text-primary"><Mail size={18} /> Gmail · 시연 전용</p>
      <h1>{bookings ? 'Gmail에서 가져온 여행' : '제주행 도착 알림'}</h1>
      {!connected ? connectionForm(bookings ? '항공권 예약 메일을 가져오고 후속 연착 알림을 확인해요.'
        : '시연 계정의 최근 메일에서 예약한 항공편의 도착 시각 변경을 찾아요.', 'Gmail 시연 키', '자동 확인 시작')
        : <div className="mt-3 flex items-center justify-between gap-2">
        <span className="sub">{busy ? '메일 확인 중…' : checked + ' 확인 · 30초마다'}</span>
        <button className="link flex items-center gap-1" disabled={busy} onClick={() => void sync(undefined, true)}><RefreshCw size={15} /> 새로고침</button>
      </div>}
      {error && <p role="alert" className="mt-4 text-warn">{error}</p>}
      <section aria-live="polite">
        <AirportCheck result={inbox?.airport_check} />
        {inbox?.airport_check?.state === 'conflict' && !!inbox.airport_risks?.length &&
          <p className="mt-2 text-warn">공항 도착 시각 기준으로 영향받는 일정 · {inbox.airport_risks.join(' · ')}</p>}
        {inbox?.booking && <div className="mt-4 rounded-3xl bg-hero p-5">
          <strong>{inbox.booking.flight} · {inbox.booking.departure_airport} → {inbox.booking.location}</strong>
          <p>출발 {inbox.booking.depart.slice(0, 16).replace('T', ' ')}</p>
          <p>도착 {latest && <s className="mr-2">{inbox.booking.arrive.slice(11, 16)}</s>}
            {(latest?.after ?? inbox.booking.arrive).slice(0, 16).replace('T', ' ')}</p>
          {latest && <span className="badge">도착 시각 변경</span>}
        </div>}
        {connected && !latest && !error && <p className="box">{bookings && !inbox?.booking
          ? '아직 가져올 항공권 예약 메일이 없어요.' : '아직 이 여행에 해당하는 도착 변경 메일이 없어요.'}</p>}
        {latest && <>
          {!inbox?.booking && <div className="mt-4 rounded-3xl bg-hero p-5">
            <strong>{latest.flight} · {latest.before.slice(0, 10)} 도착 변경</strong>
            <div className="mt-2 flex items-center gap-4 text-3xl font-bold tabular-nums">
              <s className="text-hero-old">{latest.before.slice(11, 16)}</s><ArrowRight />
              {latest.after.slice(0, 10) !== latest.before.slice(0, 10) && <small>다음 날</small>}
              {latest.after.slice(11, 16)}
            </div>
          </div>}
          {latest.selection ? <h2>{latest.selection} 제안을 {latest.decision === 'apply_approved' ? '승인했어요' : '거절했어요'}</h2>
            : latest.risks.length > 0 && <><h2>영향받는 일정</h2><p>{latest.risks.join(' · ')}</p></>}
          {card && <div className="box">
            <span className="badge ok">추천 대안</span>
            <h2 className="mt-2">{card.label} · {card.cost.toLocaleString('ko-KR')}원</h2>
            <p className="mb-4">{card.detail}</p>
          </div>}
          {inbox && <DeliveryHistory deliveries={inbox.deliveries} followup={inbox.followup} />}
          {latest.drafts.length > 0 && <section>
            <h2>일정과 초안 · {latest.drafts.length}건</h2>
            {latest.drafts.map(draft => <details className="box" key={draft.kind}>
              <summary>{draftLabels[draft.kind]}</summary>
              <p className="mt-3 whitespace-pre-line text-sm">{draft.text}</p>
            </details>)}
          </section>}
          {card && <div className="mt-5">
            <p className="mb-3 text-sm text-sub">승인하면 변경 일정표를 제외한 안내를 가상 발송으로 기록해요.</p>
            <div className="flex gap-4">
              <button disabled={busy || !!error} className="link shrink-0" onClick={() => void sync('reject')}>거절</button>
              <button disabled={busy || !!error || !!needsCheck} className="primary" onClick={() => void sync('approve')}>
                {needsCheck ? '운항정보 확인 필요' : '승인하고 가상 발송'}
              </button>
            </div>
          </div>}
          <p className="mt-4 text-sm leading-6 text-sub">{latest.reason}</p>
        </>}
      </section>
      <p className="mt-6 border-t border-line pt-4 text-sm text-sub">화면을 열어 둔 동안만 확인해요. 시연 여행에만 반영되며 실제 발송이나 예약 변경은 없어요.</p>
    </main>
  )
}
