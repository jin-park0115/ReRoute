import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Mail, RefreshCw } from 'lucide-react'
import { API_URL } from '../services/api'

type Update = {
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

export function GmailPage() {
  const [key, setKey] = useState('')
  const [connected, setConnected] = useState(false)
  const [latest, setLatest] = useState<Update | null>(null)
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
      const response = await fetch(API_URL + '/gmail/sync' + (refresh ? '?refresh=true' : ''), {
        method: 'POST', signal: controller.signal, redirect: 'error',
        headers: { 'Content-Type': 'application/json', 'X-Gmail-Key': key },
        body: action ? JSON.stringify({ action, proposal_id: latest?.card?.id }) : undefined,
      })
      const data = await response.json()
      if (!response.ok) {
        if (response.status === 403) {
          setConnected(false)
          setLatest(null)
          setKey('')
        }
        if (response.status === 409) setLatest(null)
        setError(typeof data.detail === 'string' ? data.detail : '요청을 처리할 수 없어요.')
        return
      }
      setError('')
      setConnected(true)
      setLatest(data.latest)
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
        <a href="/" className="font-bold text-primary">← ReRoute</a>
        {connected && <button className="link" onClick={() => window.location.reload()}>확인 종료</button>}
      </header>
      <p className="mt-7 mb-2 flex items-center gap-2 text-sm font-bold text-primary"><Mail size={18} /> Gmail · 시연 전용</p>
      <h1>제주행 도착 알림</h1>
      {!connected ? <form className="box" onSubmit={e => { e.preventDefault(); void sync() }}>
        <p className="mb-5">시연 계정의 최근 메일에서 예약한 항공편의 도착 시각 변경을 찾아요.</p>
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
        {connected && !latest && !error && <p className="box">아직 이 여행에 해당하는 도착 변경 메일이 없어요.</p>}
        {latest && <>
          <div className="mt-4 rounded-3xl bg-hero p-5">
            <strong>{latest.flight} · {latest.before.slice(0, 10)} 도착 변경</strong>
            <div className="mt-2 flex items-center gap-4 text-3xl font-bold tabular-nums">
              <s className="text-hero-old">{latest.before.slice(11, 16)}</s><ArrowRight />
              {latest.after.slice(0, 10) !== latest.before.slice(0, 10) && <small>다음 날</small>}
              {latest.after.slice(11, 16)}
            </div>
          </div>
          {latest.selection ? <h2>{latest.selection} 제안을 {latest.decision === 'apply_approved' ? '승인했어요' : '거절했어요'}</h2>
            : latest.risks.length > 0 && <><h2>영향받는 일정</h2><p>{latest.risks.join(' · ')}</p></>}
          {card && <div className="box">
            <span className="badge ok">추천 대안</span>
            <h2 className="mt-2">{card.label} · {card.cost.toLocaleString('ko-KR')}원</h2>
            <p className="mb-4">{card.detail}</p>
            <div className="flex gap-4">
              <button disabled={busy || !!error} className="link shrink-0" onClick={() => void sync('reject')}>거절</button>
              <button disabled={busy || !!error} className="primary" onClick={() => void sync('approve')}>일정 변경 승인</button>
            </div>
          </div>}
          <p className="mt-4 text-sm leading-6 text-sub">{latest.reason}</p>
        </>}
      </section>
      <p className="mt-6 border-t border-line pt-4 text-sm text-sub">화면을 열어 둔 동안만 확인해요. 시연 여행에만 반영되며 실제 발송이나 예약 변경은 없어요.</p>
    </main>
  )
}
