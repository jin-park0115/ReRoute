import { Check, Mail } from 'lucide-react'
import { useEffect, useState } from 'react'
import { BookingCard } from '../components/bookings/BookingCard'
import { PeriodFields } from '../components/bookings/PeriodFields'
import { BackLink, BottomBar, Busy, ErrorState, Spinner, WaitButton, type Page } from '../components/common/ui'
import { accountEmail, gmailExpiresAt, googleRedirect, resumeBookings } from '../services/googleAuth'
import { personal } from '../services/session'
import { ApiError, createTrip, getBookings, type OnboardingTrip } from '../services/api'
import { loadPeriod, periodError, savePeriod, type TripPeriod } from '../services/tripPeriod'
import type { BookingRecord } from '../types/records'

const day = (ymd: string) => `${+ymd.slice(5, 7)}월 ${+ymd.slice(8, 10)}일`

/** 예약 확인(#113). Gmail 예약 메일에서 읽은 카드를 고른다. 서버가 없으면 예제로 대신하지 않고 오류를 보인다 */
export function BookingsPage({ go, onCreate, onAdd, legacyId }: { legacyId?: string; onAdd?: () => void; onCreate: (t: OnboardingTrip) => void; go: (p: Page) => void }) {
  const [data, setData] = useState<BookingRecord | 'error' | null>(null)
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const [edits, setEdits] = useState<Record<string, Record<string, string>>>({})
  const [attempt, setAttempt] = useState(0)
  const [busy, setBusy] = useState(false)
  const [made, setMade] = useState(false)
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
    <BackLink onClick={() => go('chat')}>루티</BackLink>
    {needsConsent ? <>
      <span className="mt-4 grid size-14 place-items-center rounded-full bg-chosen-bg text-primary"><Mail size={26} aria-hidden /></span>
      <h1 className="mt-4">Gmail을 연결하면<br />예약을 대신 찾아 드려요</h1>
      <p className="sub break-all">{accountEmail()}</p>
      {error && <p className="mt-4 rounded-2xl bg-warn-bg p-4 text-sm text-warn" role="alert">{error}</p>}
      {!error && resumeBookings() && <p role="status" className="mt-4 rounded-2xl bg-warn-bg p-4 text-sm text-warn">
        Gmail 연결이 끝나지 않았어요. 다시 연결하거나 Gmail 없이 계속해 주세요.
      </p>}
      <section className="mt-6" aria-label="Gmail 연결 안내">
        <ul className="space-y-3 text-[15px]">
          <li><b className="block">예약과 일정 변경 메일만 찾아요</b>
            <span className="text-sm text-sub">메일함 전체를 읽는 권한이 필요하지만, 보내거나 지우지 않아요.</span></li>
          <li><b className="block">직접 고른 예약만 일정에 넣어요</b></li>
          <li><b className="block">찾은 메일 내용 일부를 AI에 보내요</b>
            <span className="text-sm text-sub">OpenAI 또는 Anthropic이 예약 정보를 읽어요. 개인정보가 들어 있을 수 있어요.</span></li>
        </ul>
        <details className="fold"><summary>AI에 보내는 내용 자세히</summary>
          <ul className="list-disc space-y-1.5 pl-5 text-sm text-sub">
            <li>찾은 메일의 제목과 본문 최대 4,000자예요. 여행과 무관한 내용이 들어 있을 수 있어요.</li>
            <li>여행을 만든 뒤에도 변경·취소·회신 메일을 찾아 내용 일부와 내 예약의 이름·시각을 보낼 수 있어요.</li>
            <li>항공편이 늦거나 결항되면 바뀐 시각이나 결항 문구, 일정의 종류·시각·중요도, 수하물과 여유 시간 설정도 보낼 수 있어요.</li>
          </ul>
        </details>
        <a className="link inline-flex items-center underline" href="/privacy.html" target="_blank" rel="noopener noreferrer">개인정보처리방침</a>
      </section>
    </> : <>
      <h1>예약을 불러오지 못했어요</h1>
      <p className="sub">{error ? <span role="alert">{error}</span> : '연결 상태를 확인하고 다시 시도해 주세요.'}</p>
    </>}
    <BottomBar page="chat" go={go} cta={<>
      {needsConsent ? <WaitButton className="primary" busy={busy} onClick={async () => {
        setBusy(true)
        try { location.assign(await googleRedirect(location.origin, true, 'bookings', legacyId)) }
        catch { setError('Gmail에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요.'); setBusy(false) }
      }}>동의하고 Gmail 연결하기</WaitButton>
        : <button className="primary" onClick={() => { setError(''); setData(null); setAttempt(attempt + 1) }}>다시 시도</button>}
      <button className="link w-full text-center text-sub" onClick={() => go('chat')}>{needsConsent ? 'Gmail 없이 계속하기' : '나중에 하기'}</button>
    </>} />
  </>
  if (asking) return <>
    <BackLink onClick={() => go('chat')}>루티</BackLink>
    <h1>언제 여행하세요?</h1>
    <p className="sub">이 기간에 쓰는 예약 메일만 골라 드려요.</p>
    <div className="mt-6"><PeriodFields value={draft} onChange={setDraft} /></div>
    <BottomBar page="chat" go={go} cta={
      <button type="button" className="primary" disabled={periodError(draft) !== null}
        onClick={() => { savePeriod(draft); setData(null); setPeriod(draft) }}>이 기간 예약 찾기</button>
    } />
  </>
  if (data === 'error') return <ErrorState onRetry={() => { setData(null); setAttempt(attempt + 1) }} />
  if (!data) return <><Busy text="예약 메일을 찾고 있어요" hint="메일이 많으면 조금 더 걸려요" /><BottomBar page="chat" go={go} /></>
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
      setMade(true)
      onCreate(trip)
    } catch (e) {
      if (personal && e instanceof ApiError && e.status === 403) setData('error')
      setError(e instanceof Error ? e.message : '여행을 만들지 못했어요.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <BackLink onClick={() => go('chat')}>루티</BackLink>
      <h1>{data.cards.length ? '여행에 넣을 예약을 골라 주세요' : '이 기간의 예약을 찾지 못했어요'}</h1>
      {period && <p className="flex flex-wrap items-center gap-x-2 text-sub"><span className="tabular-nums">{day(period.start)} – {day(period.end)}</span>
        <button type="button" className="link" onClick={() => { setDraft(period); setPeriod(null) }}>기간 바꾸기</button></p>}
      {personal && <p className="text-[13px] break-all text-sub">{accountEmail()}</p>}
      {legacyId && <p className="box text-sm">예전에 만든 여행에는 일정이 저장돼 있지 않아요. 예약을 다시 고르면 새 여행을 만들고, 예전 여행은 그대로 둬요.</p>}
      {!data.cards.length && <p className="sub mt-3">기간을 바꿔 다시 찾거나, 일정을 직접 추가할 수 있어요.</p>}
      {sure.length > 0 && <section className="fill mt-3">{sure.map(card)}</section>}
      {check.length > 0 && (
        <section className="fill">
          <h2>한 번 더 확인해 주세요</h2>
          {check.map(card)}
        </section>
      )}
      {excluded.length > 0 && <p className="sub mt-4">여행 기간이 아닌 예약 {excluded.length}건은 뺐어요.</p>}

      <BottomBar page="chat" go={go} cta={!data.cards.length ? (onAdd && <button type="button" className="primary" onClick={onAdd}>일정 직접 추가하기</button>) :
        <>
          <button type="button" className="primary" disabled={count === 0 || busy || made} aria-busy={busy || made || undefined} onClick={make}>
            {made ? <><Check size={18} strokeWidth={3} className="inline align-[-3px]" aria-hidden /> 여행을 만들었어요</> : busy ? <><Spinner /> 여행을 만들고 있어요</> : count ? `예약 ${count}건으로 여행 만들기` : '예약을 골라 주세요'}
          </button>
          {error && <p role="alert" className="mt-2 text-center text-sm text-warn">{error}</p>}
        </>
      } />
    </>
  )
}
