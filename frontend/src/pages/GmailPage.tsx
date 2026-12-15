import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Mail, RefreshCw } from 'lucide-react'
import { API_URL } from '../services/api'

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
type Inbox = { latest: Update | null; deliveries: Delivery[]; followup: Followup | null; booking?: Booking | null }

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

export function GmailPage({ bookings = false, onBack }: { bookings?: boolean; onBack?: () => void }) {
  const [key, setKey] = useState('')
  const [connected, setConnected] = useState(false)
  const [inbox, setInbox] = useState<Inbox | null>(null)
  const latest = inbox?.latest
  const [checked, setChecked] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const active = useRef<AbortController | null>(null)

  async function sync(action?: Action, refresh = false) {
    if (active.current || !key) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    const timeout = window.setTimeout(() => controller.abort(), 60000)
    try {
      const query = new URLSearchParams({ bookings: String(bookings), refresh: String(refresh) })
      const response = await fetch(API_URL + '/gmail/sync?' + query, {
        method: 'POST', signal: controller.signal, redirect: 'error',
        headers: { 'Content-Type': 'application/json', 'X-Gmail-Key': key },
        body: action ? JSON.stringify({ action, proposal_id: latest?.card?.id }) : undefined,
      })
      const data = await response.json()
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
      setInbox(data)
      setChecked(new Date().toLocaleTimeString('ko-KR'))
    } catch {
      setError('서버 응답을 확인하지 못했어요. 새로고침으로 처리 결과를 확인하세요.')
    } finally {
      window.clearTimeout(timeout)
      active.current = null
      setBusy(false)
    }
  }

  useEffect(() => {
    if (!connected) return
    const timer = window.setInterval(() => {
      if (!document.hidden) void sync()
    }, 30000)
    return () => window.clearInterval(timer)
  }, [connected, key])

  const card = latest?.card
  return (
    <main className="mx-auto min-h-dvh max-w-[440px] bg-white px-6 pb-12">
      <header className="flex items-center justify-between border-b border-line py-3">
        {onBack ? <button className="link" onClick={onBack}>← ReRoute</button>
          : <a href="/" className="font-bold text-primary">← ReRoute</a>}
        {connected && <button className="link" onClick={() => window.location.reload()}>확인 종료</button>}
      </header>
      <p className="mt-7 mb-2 flex items-center gap-2 text-sm font-bold text-primary"><Mail size={18} /> Gmail · 시연 전용</p>
      <h1>{bookings ? 'Gmail에서 가져온 여행' : '제주행 도착 알림'}</h1>
      {!connected ? <form className="box" onSubmit={e => { e.preventDefault(); void sync() }}>
        <p className="mb-5">{bookings ? '항공권 예약 메일을 가져오고 후속 연착 알림을 확인해요.'
          : '시연 계정의 최근 메일에서 예약한 항공편의 도착 시각 변경을 찾아요.'}</p>
        <label className="font-bold">Gmail 시연 키
          <input type="password" autoComplete="off" required disabled={busy} value={key}
            onChange={e => setKey(e.target.value)} className="my-3 block w-full rounded-xl border border-field bg-white p-3" />
        </label>
        <button className="primary" disabled={busy || !key}>{busy ? '메일 확인 중…' : '자동 확인 시작'}</button>
      </form> : <div className="mt-3 flex items-center justify-between gap-2">
        <span className="sub">{busy ? '메일 확인 중…' : checked + ' 확인 · 30초마다'}</span>
        <button className="link flex items-center gap-1" disabled={busy} onClick={() => void sync(undefined, true)}><RefreshCw size={15} /> 새로고침</button>
      </div>}
      {error && <p role="alert" className="mt-4 text-warn">{error}</p>}
      <section aria-live="polite">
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
              <button disabled={busy || !!error} className="primary" onClick={() => void sync('approve')}>승인하고 가상 발송</button>
            </div>
          </div>}
          <p className="mt-4 text-sm leading-6 text-sub">{latest.reason}</p>
        </>}
      </section>
      <p className="mt-6 border-t border-line pt-4 text-sm text-sub">화면을 열어 둔 동안만 확인해요. 시연 여행에만 반영되며 실제 발송이나 예약 변경은 없어요.</p>
    </main>
  )
}
