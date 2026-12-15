import { ArrowLeft, LoaderCircle } from 'lucide-react'
import { useEffect, useState } from 'react'
import { BookingCard } from '../components/bookings/BookingCard'
import { BottomBar, Centered, ErrorState, type Page } from '../components/common/ui'
import { loadBookings } from '../services/records'
import type { BookingRecord } from '../types/records'

/** 예약 확인(#113). 예약 메일에서 읽은 카드를 고른다. 값·분류는 기록(booking_extract) 그대로 보여 준다 */
export function BookingsPage({ go, toast }: { go: (p: Page) => void; toast: (t: string) => void }) {
  const [data, setData] = useState<BookingRecord | 'error' | null>(null)
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const [edits, setEdits] = useState<Record<string, Record<string, string>>>({})
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let live = true
    loadBookings().then((d) => {
      if (!live) return
      setData(d)
      setPicked(Object.fromEntries(d.cards.map((c) => [c.id, c.status === 'sure'])))  // 확실만 미리 체크
    }, () => { if (live) setData('error') })
    return () => { live = false }
  }, [attempt])

  if (data === 'error') return <ErrorState onRetry={() => { setData(null); setAttempt(attempt + 1) }} />
  if (!data) return <Centered><LoaderCircle size={36} className="animate-spin text-primary" aria-hidden /></Centered>

  const card = (c: BookingRecord['cards'][number]) => (
    <BookingCard key={c.id} card={c} checked={!!picked[c.id]} onCheck={(on) => setPicked({ ...picked, [c.id]: on })}
      edits={edits[c.id] ?? {}} onEdit={(f, v) => setEdits({ ...edits, [c.id]: { ...edits[c.id], [f]: v } })} />
  )
  const sure = data.cards.filter((c) => c.status === 'sure')
  const check = data.cards.filter((c) => c.status === 'check')
  const excluded = data.cards.filter((c) => c.status === 'excluded')
  const count = data.cards.filter((c) => picked[c.id]).length

  const make = () => {
    // ponytail: 서버(#110 POST /trip) 전이라 고른 카드로 여행을 만들지 않고 미리 만든 시연 여행으로 이어 간다
    toast(`예약 ${count}건으로 여행을 만들었어요`)
    go('itinerary')
  }

  return (
    <>
      <button type="button" className="link flex items-center gap-1" onClick={() => go('home')}>
        <ArrowLeft size={18} aria-hidden /> 오늘로
      </button>
      <h1>이번 여행에 함께 가져올 예약을 확인해 주세요</h1>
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
          <button type="button" className="primary" disabled={count === 0} onClick={make}>
            {count ? `예약 ${count}건으로 여행 만들기　→` : '가져올 예약을 골라 주세요'}
          </button>
          <p className="sub text-center">시연에서는 미리 만든 여행으로 이어져요.</p>
        </>
      } />
    </>
  )
}
