import { ArrowLeft, LoaderCircle } from 'lucide-react'
import { useEffect, useState } from 'react'
import { BookingCard } from '../components/bookings/BookingCard'
import { BottomBar, Centered, ErrorState, type Page } from '../components/common/ui'
import { loadBookings } from '../services/records'
import { API_URL, createTrip, getBookings, type OnboardingTrip } from '../services/api'
import type { BookingRecord, Snapshot } from '../types/records'

/** 예약 확인(#113). 예약 메일에서 읽은 카드를 고른다. 값·분류는 기록(booking_extract) 그대로 보여 준다 */
export function BookingsPage({ go, toast, onCreate, legacyId }: { legacyId?: string; onCreate: (t: OnboardingTrip) => void; go: (p: Page) => void; toast: (t: string) => void }) {
  const [data, setData] = useState<BookingRecord | 'error' | null>(null)
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const [edits, setEdits] = useState<Record<string, Record<string, string>>>({})
  const [attempt, setAttempt] = useState(0)
  const [created, setCreated] = useState<(Snapshot & { tz: string }) | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let live = true
    const request = legacyId ? getBookings(legacyId) : loadBookings()
    request.then((d) => {
      if (!live) return
      setData(d)
      setPicked(Object.fromEntries(d.cards.map((c) => [c.id, (!legacyId && c.status === 'sure') || !!d.picked?.includes(c.id)])))
    }, () => { if (live) setData('error') })
    return () => { live = false }
  }, [attempt, legacyId])

  if (data === 'error') return <ErrorState onRetry={() => { setData(null); setAttempt(attempt + 1) }} />
  if (!data) return <Centered><LoaderCircle size={36} className="animate-spin text-primary" aria-hidden /></Centered>
  if (created) return <>
    <h1>선택한 예약으로 여행을 만들었어요</h1>
    <p className="sub">여행 일정표 · {created.tz}</p>
    <section className="box">{created.items.map((item) => <div key={item.id} className="border-b border-line py-3">
      <b>{item.name ?? item.flight ?? item.id}</b>
      <p className="sub">{item.at ?? item.pickup_at ?? item.arrive ?? item.checkin_until ?? '시각 미정'}</p>
    </div>)}</section>
    <button className="link" onClick={() => {
      setCreated(null)
      setData(null)
      setEdits({})
      setAttempt(attempt + 1)
    }}>예약 선택으로 돌아가기</button>
    <BottomBar page="bookings" go={go} />
  </>

  const card = (c: BookingRecord['cards'][number]) => (
    <BookingCard key={c.id} card={c} checked={!!picked[c.id]} onCheck={(on) => setPicked({ ...picked, [c.id]: on })}
      edits={edits[c.id] ?? {}} onEdit={(f, v) => setEdits({ ...edits, [c.id]: { ...edits[c.id], [f]: v } })} />
  )
  const sure = data.cards.filter((c) => c.status === 'sure')
  const check = data.cards.filter((c) => c.status === 'check')
  const excluded = data.cards.filter((c) => c.status === 'excluded')
  const count = data.cards.filter((c) => picked[c.id]).length

  const make = async () => {
    if (!API_URL) {
      toast('준비된 제주 예제 여행을 보여 드려요')
      go('itinerary')
      return
    }
    setBusy(true)
    setError('')
    try {
      const selected = Object.fromEntries(data.cards.filter((c) => picked[c.id]).map((c) => [c.id, edits[c.id] ?? {}]))
      const trip = await createTrip(selected, legacyId)
      setCreated(trip)
      onCreate(trip)
    } catch (e) {
      setError(e instanceof Error ? e.message : '여행을 만들지 못했어요.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button type="button" className="link flex items-center gap-1" onClick={() => go('home')}>
        <ArrowLeft size={18} aria-hidden /> 홈으로
      </button>
      <h1>이번 여행에 함께 가져올 예약을 확인해 주세요</h1>
      {legacyId && <p className="box">이전 버전에는 일정이 저장되지 않았어요. 남아 있는 예약을 다시 선택하면 새 여행을 만들어요. 기존 여행은 그대로 유지돼요.</p>}
      <p className="sub">메일에서 읽은 예약이에요. 원문에서 근거를 찾은 값만 채웠어요.</p>

      <section className="box">{sure.map(card)}</section>
      {check.length > 0 && (
        <section>
          <h2>확인이 필요해요</h2>
          <div className="box mt-0">{check.map(card)}</div>
        </section>
      )}
      {excluded.length > 0 && <p className="sub mt-4">여행 기간 밖이라 뺀 예약 {excluded.length}건</p>}

      <BottomBar page="bookings" go={go} cta={
        <>
          <button type="button" className="primary" disabled={count === 0 || busy} onClick={make}>
            {busy ? '여행 만드는 중' : count ? (API_URL ? `예약 ${count}건으로 여행 만들기　→` : '제주 예제 여행 보기　→') : '가져올 예약을 골라 주세요'}
          </button>
          {error && <p role="alert" className="sub">{error}</p>}
          {!API_URL && <p className="sub text-center">지금은 고른 예약 대신 준비된 제주 예제 여행을 보여 드려요.</p>}
        </>
      } />
    </>
  )
}
