import { useEffect, useState } from 'react'
import { gmailExpiresAt, googleRedirect } from '../../services/googleAuth'
import type { ServerTrip } from '../../types/records'

type Monitor = NonNullable<ServerTrip['gmail_monitor']>

/** 탭에서만 유효한 권한이다. 여행 데이터를 다시 요청하지 않아도 만료를 알린다. */
export function GmailNotice({ monitor, compact = false }: { monitor: Monitor; compact?: boolean }) {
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

  const paused = until <= now || monitor.error === 'reconnect'
  if (compact && paused) return <section role="status" className="mt-2 flex w-full items-center justify-between gap-2 rounded-xl bg-warn-bg px-3 text-sm text-warn">
    <span>{error ? '연결을 다시 시도해 주세요.' : '새 메일 확인이 멈췄어요.'}</span>
    <button type="button" disabled={busy} className="link min-h-11 shrink-0" onClick={reconnect}>Gmail 다시 연결</button>
  </section>
  return <>
    {paused ? <section className="sticky top-0 z-10 mb-3 rounded-2xl bg-warn-bg px-4 pt-3 text-sm text-warn" role="status">
      <b>Gmail 연결이 끊겨 새 메일 확인이 멈췄어요.</b>
      <p className="mt-1">저장된 일정은 그대로예요. 새 메일을 확인하려면 같은 Google 계정으로 다시 연결해 주세요.</p>
      {error && <p role="alert">연결을 시작하지 못했어요. 잠시 후 다시 시도해 주세요.</p>}
      <button type="button" disabled={busy} className="link min-h-11" onClick={reconnect}>Gmail 다시 연결</button>
    </section> : monitor.error === 'unavailable' &&
      <p role="status" className="box text-warn">새 메일을 확인하지 못했어요. 잠시 후 여행을 다시 열어 주세요.</p>}
    {!compact && monitor.missing.length > 0 && <p className="mb-3 rounded-2xl bg-choice px-4 py-3 text-sm leading-6">
      <b>예약 메일에서 확인하지 못했어요</b><br />{monitor.missing.join(' · ')}
      <span className="block text-sub">이 정보가 필요한 일정은 이동 가능 여부를 아직 판단할 수 없어요.</span>
    </p>}
  </>
}
