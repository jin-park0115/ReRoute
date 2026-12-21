import { ArrowLeft, LoaderCircle } from 'lucide-react'
import { useEffect, useState } from 'react'
import { BookingCard } from '../components/bookings/BookingCard'
import { PeriodFields } from '../components/bookings/PeriodFields'
import { BottomBar, Centered, ErrorState, type Page } from '../components/common/ui'
import { accountEmail, gmailExpiresAt, googleRedirect, resumeBookings } from '../services/googleAuth'
import { personal } from '../services/session'
import { ApiError, createTrip, getBookings, type OnboardingTrip } from '../services/api'
import { loadPeriod, periodError, savePeriod, type TripPeriod } from '../services/tripPeriod'
import type { BookingRecord } from '../types/records'

const day = (ymd: string) => `${+ymd.slice(5, 7)}월 ${+ymd.slice(8, 10)}일`

/** 예약 확인(#113). Gmail 예약 메일에서 읽은 카드를 고른다. 서버가 없으면 예제로 대신하지 않고 오류를 보인다 */
export function BookingsPage({ go, onCreate, legacyId }: { legacyId?: string; onCreate: (t: OnboardingTrip) => void; go: (p: Page) => void }) {
  const [data, setData] = useState<BookingRecord | 'error' | null>(null)
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const [edits, setEdits] = useState<Record<string, Record<string, string>>>({})
  const [attempt, setAttempt] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const needsConsent = personal && gmailExpiresAt() <= Date.now()
  // 여행 기간을 먼저 고른다(그 기간의 예약만 '확실'). 예전 여행을 다시 고를 때는 기간을 묻지 않는다
  const [period, setPeriod] = useState<TripPeriod | null>(() => legacyId ? null : loadPeriod())
  const [draft, setDraft] = useState<TripPeriod>(() => loadPeriod() ?? { start: '', end: '' })
  const asking = !legacyId && !period

  useEffect(() => {
    if (needsConsent || asking) return
    let live = true
    getBookings(legacyId).then((d) => {
      if (!live) return
      setData(d)
      setPicked(Object.fromEntries(d.cards.map((c) => [c.id, (!legacyId && c.status === 'sure') || !!d.picked?.includes(c.id)])))
    }, (e) => {
      if (!live) return
      if (personal && e instanceof ApiError) setError(e.message)
      setData('error')
    })
    return () => { live = false }
  }, [attempt, legacyId, needsConsent, asking])

  if (personal && (needsConsent || data === 'error')) return <>
    <button className="link min-h-11" onClick={() => go('chat')}>루티로 돌아가기</button>
    <h1>내 Gmail에서 예약 불러오기</h1>
    <p className="sub break-all">{accountEmail()}</p>
    {error && <p className="box" role="alert">{error}</p>}
    {needsConsent && !error && resumeBookings() && <p role="status" className="box text-warn">
      Gmail 읽기 권한을 확인하지 못했어요. 다시 연결하거나 Gmail 없이 계속해 주세요.
    </p>}
    {needsConsent ? <>
      <section className="box mb-4">
        <h2 className="mt-0">Gmail 연결은 선택이에요</h2>
        <p className="mt-2 text-sub">Google에서 메일함 전체를 읽을 수 있는 권한을 요청해요. 루티는 예약과 일정 변경 메일을 찾고, 직접 고른 예약만 일정에 넣어요.</p>
        <p className="mt-2 text-sub">예약을 고르기 전에 검색된 메일의 제목과 새 본문 최대 4,000자를 OpenAI 또는 Anthropic에 보내 예약 정보를 찾을 수 있어요. 여행과 무관한 내용이나 개인정보도 포함될 수 있어요.</p>
        <p className="mt-2 text-sub">지연·결항 때 먼저 할 일을 추천하려고 변경 시각 또는 결항 문구, 일정 종류·시각·필수 여부, 수하물과 여유 시간 설정을 AI에 보낼 수 있어요.</p>
        <p className="mt-2 text-sub">메일을 보내거나 삭제하지 않아요. 연결하지 않아도 직접 일정을 추가할 수 있어요.</p>
        <a className="link inline-block py-3 underline" href="/privacy.html" target="_blank" rel="noopener noreferrer">개인정보처리방침</a>
      </section>
      <button className="primary" disabled={busy} onClick={async () => {
        setBusy(true)
        try { location.assign(await googleRedirect(location.origin, true, 'bookings', legacyId)) }
        catch { setError('계정 설정을 확인해 주세요.'); setBusy(false) }
      }}>이 계정으로 Gmail 읽기 연결</button>
    </> : <>
      {!error && <p className="box" role="alert">예약을 불러오지 못했어요.</p>}
      <button className="primary" onClick={() => { setError(''); setData(null); setAttempt(attempt + 1) }}>다시 시도</button>
    </>}
    <button className="link min-h-11 w-full text-center" onClick={() => go('chat')}>{needsConsent ? 'Gmail 없이 계속하기' : '나중에 다시 할게요'}</button>
    <BottomBar page="bookings" go={go} />
  </>
  if (asking) return <>
    <button type="button" className="link flex items-center gap-1" onClick={() => go('home')}>
      <ArrowLeft size={18} aria-hidden /> 홈으로
    </button>
    <h1>언제 여행하세요?</h1>
    <p className="sub">이 기간에 쓰는 예약 메일만 골라 드려요.</p>
    <div className="mt-6"><PeriodFields value={draft} onChange={setDraft} /></div>
    <BottomBar page="bookings" go={go} cta={
      <button type="button" className="primary" disabled={periodError(draft) !== null}
        onClick={() => { savePeriod(draft); setData(null); setPeriod(draft) }}>이 기간 예약 찾기</button>
    } />
  </>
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

  const make = async () => {
    setBusy(true)
    setError('')
    try {
      const selected = Object.fromEntries(data.cards.filter((c) => picked[c.id]).map((c) => [c.id, edits[c.id] ?? {}]))
      const trip = await createTrip(selected, legacyId)
      onCreate(trip)
      go('itinerary') // 만든 여행은 내 일정 화면(지도·시간 순)에서 바로 본다
    } catch (e) {
      if (personal && e instanceof ApiError && e.status === 403) setData('error')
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

      {period && <p className="sub">여행 기간 {day(period.start)} – {day(period.end)}{' '}
        <button type="button" className="link min-h-11" onClick={() => { setDraft(period); setPeriod(null) }}>기간 바꾸기</button></p>}
      {personal && <p className="sub break-all">{accountEmail()}</p>}
      {personal && !data.cards.length && <p className="box">날짜와 시각을 확인할 수 있는 예약이 없어요. 일정은 직접 추가할 수 있어요.</p>}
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
            {busy ? '여행 만드는 중' : count ? `예약 ${count}건으로 여행 만들기　→` : '가져올 예약을 골라 주세요'}
          </button>
          {error && <p role="alert" className="sub">{error}</p>}
        </>
      } />
    </>
  )
}
