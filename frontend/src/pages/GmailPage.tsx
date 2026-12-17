import { useEffect, useRef, useState } from 'react'
import { airport, iconFor } from '../components/common/labels'
import { BottomBar, Header, Line, type Page } from '../components/common/ui'
import { AirportCheck, type AirportResult } from '../components/flight/AirportCheck'
import { FlightHero } from '../components/flight/FlightHero'
import { API_URL } from '../services/api'
import { dayKey, dayLabel, hhmm } from '../services/tripView'

type Booking = { flight: string; departure_airport: string; location: string; depart: string; arrive: string }
type ReservationImpact = { status: 'conflict' | 'review'; reason: string; proposal?: string }
type Itinerary = {
  outbound: Booking; inbound: Booking
  outbound_arrival?: string | null; inbound_arrival?: string | null
  recommendation?: { status: 'pending' | 'ready' | 'fallback'; label?: string; text?: string }
  items: { kind: 'rental' | 'hotel' | 'restaurant'; name: string; detail: string; at: string; end: string | null; notices: string[]; impact?: ReservationImpact | null }[]
}
type PublicFlight = { itinerary?: Itinerary; arrival_source?: 'kac'; airport_check?: AirportResult; booking: Booking | null; arrival: string | null }
const GMAIL_TZ = 'Asia/Seoul'

export function MailItinerary({ itinerary }: { itinerary: Itinerary }) {
  const { outbound, inbound, items } = itinerary
  const flights = [
    { booking: outbound, changed: itinerary.outbound_arrival, route: '김포 → 제주' },
    { booking: inbound, changed: itinerary.inbound_arrival, route: '제주 → 김포' },
  ]
  const rows = [
    ...flights.map(({ booking, changed, route }) => ({
      at: booking.depart, title: `${route} · ${booking.flight}`, kind: 'flight',
      detail: changed
        ? `도착 예정 ${hhmm(booking.arrive, GMAIL_TZ)} → ${hhmm(changed, GMAIL_TZ)} · Gmail 변경 메일`
        : `${hhmm(booking.arrive, GMAIL_TZ)} 도착 예정`,
      notices: [], impact: null,
    })),
    ...items.flatMap(item => {
      const action = { rental: '렌터카 픽업', hotel: '숙소 체크인', restaurant: '스시 오마카세 런치' }[item.kind]
      const row = {
        at: item.at, title: action, detail: [item.name, item.detail].filter(Boolean).join(' · '),
        kind: item.kind === 'restaurant' ? 'appointment' : item.kind, notices: item.notices, impact: item.impact,
      }
      return item.end ? [row, { ...row, at: item.end, title: item.kind === 'rental' ? '렌터카 반납' : '숙소 체크아웃', notices: [], impact: null }] : [row]
    }),
  ].sort((a, b) => Date.parse(a.at) - Date.parse(b.at))

  return [0, 1, 2].map(day => {
    const date = new Date(Date.parse(outbound.depart) + day * 86_400_000).toISOString()
    const key = dayKey(date, GMAIL_TZ)
    return <section key={day} aria-label={`${day + 1}일차`}>
      <h2 className="mt-6 mb-2">{day + 1}일차 · {dayLabel(date, GMAIL_TZ)}</h2>
      {rows.filter(row => row.at.slice(0, 10) === key).map(row => <div key={row.title + row.at}>
        <Line icon={iconFor(row.kind)} time={hhmm(row.at, GMAIL_TZ)} title={row.title} detail={row.detail}
          badge={row.impact ? { text: row.impact.status === 'conflict' ? '시간 조정 필요' : '이동 시간 확인', tone: 'warn' } : undefined} />
        {row.impact && <div className="ml-14 mb-3 rounded-2xl bg-warn-bg p-3 text-sm">
          <p>{row.impact.reason}</p>
          {row.impact.proposal && <p className="mt-1 font-semibold">{row.impact.proposal}</p>}
        </div>}
        {row.notices.length > 0 && <details className="ml-14 mb-3 text-sm text-sub">
          <summary>메일 이용 안내</summary>
          <ul className="my-2 space-y-1">{row.notices.map(notice => <li key={notice}>{notice}</li>)}</ul>
        </details>}
      </div>)}
    </section>
  })
}

export function GmailPage({ onBack, onRoutie, onboardingHref }: {
  onBack?: () => void
  onRoutie?: () => void
  onboardingHref?: string
}) {
  const [publicFlight, setPublicFlight] = useState<PublicFlight | null>(null)
  const [checked, setChecked] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [page, setPage] = useState<Page>('home')
  const active = useRef<AbortController | null>(null)

  async function sync() {
    if (active.current || !API_URL) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    const timeout = window.setTimeout(() => controller.abort(), 60000)
    try {
      const response = await fetch(API_URL + '/gmail/public-flight', { signal: controller.signal, redirect: 'error' })
      const data = await response.json()
      if (active.current !== controller) return
      if (!response.ok) {
        setError(typeof data.detail === 'string' ? data.detail : '요청을 처리할 수 없어요.')
        return
      }
      setError('')
      setPublicFlight(data)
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
    void sync()
    const timer = window.setInterval(() => {
      if (!document.hidden) void sync()
    }, 30000)
    return () => {
      window.clearInterval(timer)
      const controller = active.current
      active.current = null
      controller?.abort()
    }
  }, [])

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
      {onBack && <button type="button" className="link min-h-11" onClick={onBack}>← 돌아가기</button>}
      <Header trip={destination ? `${destination} 여행` : '내 여행'} onTrip={() => go('itinerary')} />
      <div className="mb-4 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <span className="sub">Gmail 테스트 예약{checked && ` · ${checked} 확인`}</span>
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
            arrival, openRisks: itinerary?.items.filter(item => item.impact?.status === 'conflict').map(item => item.kind) ?? [], tz: GMAIL_TZ,
          }} />}
        </div>
        <AirportCheck result={check} />
        {itinerary?.recommendation && <section aria-live="polite" className="box mt-4">
          <h2>루티의 다음 행동 제안</h2>
          {itinerary.recommendation.status === 'ready'
            ? <p className="mt-2"><strong>{itinerary.recommendation.label}</strong> · {itinerary.recommendation.text}</p>
            : <p className="sub mt-2">{itinerary.recommendation.status === 'pending'
              ? '예약과 지연 영향을 바탕으로 다음 행동을 확인하고 있어요.'
              : '각 일정에 표시된 조치와 확인 근거를 확인해 주세요.'}</p>}
        </section>}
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
