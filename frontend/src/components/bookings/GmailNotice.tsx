import { useEffect, useEffectEvent, useState } from 'react'
import { gmailExpiresAt, googleRedirect } from '../../services/googleAuth'
import { getTrip, gmailWatch, type OnboardingTrip } from '../../services/api'
import type { ServerTrip } from '../../types/records'

type Monitor = NonNullable<ServerTrip['gmail_monitor']>

/** 탭에서만 유효한 권한이다. 여행 데이터를 다시 요청하지 않아도 만료를 알린다. */
export function GmailNotice({ monitor, compact = false, tripId, onUpdate }: {
  monitor: Monitor; compact?: boolean; tripId?: string; onUpdate?: (trip: OnboardingTrip) => void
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

  const [consent, setConsent] = useState(false)
  const [failed, setFailed] = useState(false)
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
        if (live) setFailed(false)
      } catch { if (live) setFailed(true) }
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

  async function changeWatch(stop: boolean) {
    if (!tripId || !onUpdate) return
    setBusy(true)
    setFailed(false)
    try {
      if (stop) {
        await gmailWatch(tripId, true)
        const next = await getTrip()
        if (next.instance_id === tripId) onUpdate(next)
      } else {
        location.assign(await googleRedirect(location.origin, true, 'trip', undefined, tripId))
      }
    } catch { setFailed(true) }
    finally { setBusy(false) }
  }

  const notice = monitor.notice
  const panel = <>
    {notice && <section role="status" className="box my-2 text-sm">
      <b>항공사 메일 · {notice.flight} {notice.cancelled ? '결항 안내' :
        notice.unclear || !notice.after ? '변경 내용 확인 필요' : '도착 예정 ' + notice.after.slice(5, 16).replace('T', ' ')}</b>
      {notice.priority && <p className="mt-1">{notice.priority}</p>}
    </section>}
    {watch && tripId && <section className="box my-2 text-sm" aria-label="항공 메일 자동 감지">
      {watching || unavailable ? <>
        <b>{unavailable ? '자동 감지 상태를 확인하지 못했어요. 잠시 후 다시 확인할게요.' : watch.status === 'retry' ? '자동 감지를 다시 시도하고 있어요' : '지연·결항 메일 자동 감지 중'}</b>
        {!unavailable && <p>앱을 닫아도 확인해요. 결과는 이 여행에서 확인할 수 있어요.</p>}
        <button type="button" className="link min-h-11" disabled={busy || !enabled} onClick={() => changeWatch(true)}>감지 중지 및 저장 권한 삭제</button>
      </> : <>
        {watch.status === 'reconnect' && <p>자동 감지 권한이 만료됐어요. 다시 동의해 주세요.</p>}
        <button type="button" className="link min-h-11" aria-expanded={consent} onClick={() => setConsent(!consent)}>앱을 닫아도 지연·결항 확인하기</button>
        {consent && <>
          <p>이 여행의 항공편 변경을 확인하기 위해 Gmail 갱신 토큰과 감지 결과를 암호화해 Supabase에 최대 7일간 보관해요. 로그아웃 후에도 확인하며, 감지를 중지하거나 여행을 종료하면 저장한 권한을 삭제해요.</p>
          <p>메일함 전체 읽기 권한으로 변경 메일을 검색해요. 대응 순서를 정할 때 변경 시각 또는 결항 문구, 일정 종류·시각·필수 여부, 수하물과 여유 시간 설정을 AI에 보낼 수 있어요. 메일 원문은 저장하지 않아요. 예약을 변경하거나 메일을 보내지 않아요.</p>
          <button type="button" className="link min-h-11" disabled={busy || !enabled} onClick={() => changeWatch(false)}>동의하고 Google에서 연결</button>
        </>}
      </>}
      {failed && <p role="alert">감지 상태를 확인하지 못했어요. 잠시 후 다시 확인해 주세요.</p>}
    </section>}
  </>
  const paused = !watching && !unavailable && (until <= now || monitor.error === 'reconnect')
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
    {/* 한 줄로 접어 두고, 누르면 무엇이 빠졌는지 펼친다 */}
    {!compact && monitor.missing.length > 0 && <details className="mb-3 rounded-2xl bg-choice px-4 text-sm leading-6">
      <summary className="min-h-11 cursor-pointer py-2.5 text-sub">메일에 없는 이동 정보 {monitor.missing.length}개 · 일부 이동은 판단을 미뤄요</summary>
      <p className="pb-3">{monitor.missing.join(' · ')}
        <span className="block text-sub">이 정보가 필요한 일정은 이동 가능 여부를 아직 판단할 수 없어요.</span></p>
    </details>}
  </>
}
