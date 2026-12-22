import { useEffect, useEffectEvent, useState } from 'react'
import { gmailExpiresAt, googleRedirect } from '../../services/googleAuth'
import { getTrip, gmailWatch, type OnboardingTrip } from '../../services/api'
import type { ServerTrip } from '../../types/records'

type Monitor = NonNullable<ServerTrip['gmail_monitor']>

/** 서버 Gmail 세션(처음 연결부터 55분)이다. 여행 데이터를 다시 요청하지 않아도 만료를 알린다.
 * 앱을 닫아도 감지(켜기·끄기)는 루티 화면의 Gmail 토글(chat/Connections)에서 한다. 여기서는 결과만 확인한다. */
export function GmailNotice({ monitor, compact = false, inSheet = false, onAttention, tripId, onUpdate }: {
  monitor: Monitor; compact?: boolean; inSheet?: boolean; onAttention?: (value: boolean) => void; tripId?: string; onUpdate?: (trip: OnboardingTrip) => void
}) {
  const until = gmailExpiresAt()
  const [now, setNow] = useState(Date.now)
  const [error, setError] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!until) return
    const check = () => setNow(Date.now())
    const timer = window.setTimeout(check, Math.max(0, until - Date.now()))
    document.addEventListener('visibilitychange', check)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', check)
    }
  }, [until])

  async function reconnect() {
    setBusy(true)
    try {
      location.assign(await googleRedirect(location.origin, true, 'trip'))
    } catch {
      setError(true)
      setBusy(false)
    }
  }

  const watch = monitor.watch
  const watching = watch?.status === 'active' || watch?.status === 'retry'
  const unavailable = watch?.status === 'unavailable'
  const enabled = !!onUpdate
  const update = useEffectEvent((next: OnboardingTrip) => {
    if (next.instance_id === tripId) onUpdate?.(next)
  })
  // 화면은 서버 판정 버전만 확인한다. 이 요청에 Gmail 토큰을 붙이지 않는다.
  useEffect(() => {
    if ((!watching && !unavailable) || !tripId || !enabled || busy) return
    let live = true
    let running = false
    async function check() {
      if (!live || running || document.hidden) return
      running = true
      try {
        const status = await gmailWatch(tripId!)
        if (live && (status.version !== watch?.version || status.status !== watch?.status)) {
          const next = await getTrip()
          if (live) update(next)
        }
      } catch { /* 다음 확인에서 다시 본다 */ }
      finally { running = false }
    }
    const timer = window.setInterval(check, 15000)
    document.addEventListener('visibilitychange', check)
    return () => {
      live = false
      clearInterval(timer)
      document.removeEventListener('visibilitychange', check)
    }
  }, [watching, unavailable, tripId, enabled, busy, watch?.status, watch?.version])

  const panel = !inSheet && <FlightNotice monitor={monitor} brief />
  const paused = !watching && !unavailable && (until <= now || monitor.error === 'reconnect')
  const attention = paused || unavailable || watch?.status === 'reconnect' || monitor.error === 'unavailable'
  useEffect(() => { onAttention?.(attention) }, [attention, onAttention])
  if (compact && paused) return <>{panel}<section role="status" className="mt-2 flex w-full items-center justify-between gap-2 rounded-xl bg-warn-bg px-3 text-sm text-warn">
    <span>{error ? '연결을 다시 시도해 주세요.' : '새 메일 확인이 멈췄어요.'}</span>
    <button type="button" disabled={busy} className="link min-h-11 shrink-0" onClick={reconnect}>Gmail 다시 연결</button>
  </section></>
  return <>
    {panel}
    {paused ? <section className="sticky top-0 z-10 mb-3 rounded-2xl bg-warn-bg px-4 pt-3 text-sm text-warn" role="status">
      <b>Gmail 연결이 끊겨 새 메일 확인이 멈췄어요.</b>
      <p className="mt-1">저장된 일정은 그대로예요. 새 메일을 확인하려면 같은 Google 계정으로 다시 연결해 주세요.</p>
      {error && <p role="alert">연결을 시작하지 못했어요. 잠시 후 다시 시도해 주세요.</p>}
      <button type="button" disabled={busy} className="link min-h-11" onClick={reconnect}>Gmail 다시 연결</button>
    </section> : monitor.error === 'unavailable' &&
      <p role="status" className="box text-warn">새 메일을 확인하지 못했어요. 잠시 후 여행을 다시 열어 주세요.</p>}
  </>
}

export function flightNotices(monitor?: Monitor) {
  return monitor?.notices ?? (monitor?.notice ? [monitor.notice] : [])
}

export function flightStatus(monitor?: Monitor, n = monitor?.notice) {
  if (n?.cancelled) return n.flight + ' 결항'
  if (n?.unclear) return n.flight + ' 변경 내용 확인 필요'
  if (!monitor || (n?.after && n.after !== n.before)) return
  if (monitor.error === 'reconnect') return 'Gmail 다시 연결 필요'
  if (monitor.error || ['retry', 'unavailable'].includes(monitor.watch?.status ?? '')) return '새 메일 확인 지연'
  if (monitor.checking) return '항공편 변경 조회 중'
}

/** brief: 도착 시각과 위험을 이미 보여 주는 화면(홈·내 일정)에서는 한 편의 지연을 되풀이하지 않는다. 자세한 안내는 루티에 둔다 */
export function FlightNotice({ monitor, brief = false }: { monitor: Monitor; brief?: boolean }) {
  const all = flightNotices(monitor)
  const notices = all.filter(n => !brief || all.length > 1 || n.cancelled || n.unclear || !n.after)
  const status = flightStatus(monitor)
  return <>
    {!all.length && status && <p role="status" className="box my-2 text-sm">{status}</p>}
    {notices.map(notice => <section key={notice.flight_id ?? notice.flight} role="status" className="box my-2 text-sm">
      <b>항공사 메일 · {notice.flight} {notice.cancelled ? '결항 안내' :
        notice.unclear || !notice.after ? '변경 내용 확인 필요' : '도착 예정 ' + notice.after.slice(5, 16).replace('T', ' ')}</b>
      {notice.priority && <p className="mt-1">{notice.priority}</p>}
      {!!Object.keys(notice.warnings ?? {}).length &&
        <p className="mt-1 text-warn">{[...new Set(Object.values(notice.warnings!))].join(' · ')}</p>}
    </section>)}
  </>
}
