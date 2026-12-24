import { plainWarning } from '../../services/plainText'
import { useEffect, useEffectEvent, useState } from 'react'
import { gmailExpiresAt, googleRedirect } from '../../services/googleAuth'
import { getTrip, gmailWatch, type OnboardingTrip } from '../../services/api'
import type { ServerTrip } from '../../types/records'
import { WaitButton } from '../common/ui'

type Monitor = NonNullable<ServerTrip['gmail_monitor']>

/** 화면을 연 채로 새 소식을 확인하는 간격(ms). 서버 감지 중이면 판정 버전만 자주 보고, 아니면 여행을 다시 열어 메일을 읽게 한다.
 * 서버는 여행별로 60초에 한 번만 메일을 읽는다. 0이면 확인하지 않는다 */
export const refreshEvery = (watched: boolean, connected: boolean) => watched ? 15000 : connected ? 61000 : 0

/** 서버 Gmail 세션(처음 연결부터 55분)이다. 여행 데이터를 다시 요청하지 않아도 만료를 알린다.
 * 앱을 닫아도 감지(켜기·끄기)는 루티 화면의 Gmail 토글(chat/Connections)에서 한다. 여기서는 결과만 확인한다. */
export function GmailNotice({ monitor, compact = false, inSheet = false, quiet = false, onAttention, tripId, onUpdate }: {
  monitor: Monitor; compact?: boolean; inSheet?: boolean; quiet?: boolean; onAttention?: (value: boolean) => void; tripId?: string; onUpdate?: (trip: OnboardingTrip) => void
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
  const watched = watching || unavailable
  const every = refreshEvery(watched, until > now && monitor.error !== 'reconnect')
  // 서버 감지 중에는 판정 버전만 확인한다. 이 요청에 Gmail 토큰을 붙이지 않는다.
  useEffect(() => {
    if (!every || !tripId || !enabled || busy) return
    let live = true
    let running = false
    async function check() {
      if (!live || running || document.hidden) return
      running = true
      try {
        const status = watched ? await gmailWatch(tripId!) : null
        if (live && (!status || status.version !== watch?.version || status.status !== watch?.status)) {
          const next = await getTrip()
          if (live) update(next)
        }
      } catch { /* 다음 확인에서 다시 본다 */ }
      finally { running = false }
    }
    const timer = window.setInterval(check, every)
    document.addEventListener('visibilitychange', check)
    return () => {
      live = false
      clearInterval(timer)
      document.removeEventListener('visibilitychange', check)
    }
  }, [every, watched, tripId, enabled, busy, watch?.status, watch?.version])

  // 홈·일정은 제목과 시간표가 같은 소식을 이미 보여 준다(quiet)
  const panel = !inSheet && !quiet && <FlightNotice monitor={monitor} brief />
  const paused = !watching && !unavailable && (until <= now || monitor.error === 'reconnect')
  const attention = paused || unavailable || watch?.status === 'reconnect' || monitor.error === 'unavailable'
  useEffect(() => { onAttention?.(attention) }, [attention, onAttention])
  if (compact && paused) return <>{panel}<section role="status" className="mt-3 mb-3 flex w-full items-center justify-between gap-3 rounded-2xl bg-warn-bg px-4 py-1 text-sm">
    <span>{error ? '연결하지 못했어요. 다시 눌러 주세요.' : 'Gmail 연결이 끊겼어요. 새 소식을 받으려면 다시 연결해 주세요.'}</span>
    <WaitButton busy={busy} className="link shrink-0 font-bold" aria-label="Gmail 다시 연결" onClick={reconnect}>다시 연결</WaitButton>
  </section></>
  return <>
    {panel}
    {paused ? <section className="sticky top-0 z-10 mb-3 rounded-2xl bg-warn-bg px-4 pt-3 text-sm text-warn" role="status">
      <b>Gmail 연결이 끊겨 새 메일 확인이 멈췄어요.</b>
      <p className="mt-1">저장된 일정은 그대로예요. 새 메일을 확인하려면 같은 Google 계정으로 다시 연결해 주세요.</p>
      {error && <p role="alert">연결을 시작하지 못했어요. 잠시 후 다시 시도해 주세요.</p>}
      <WaitButton busy={busy} className="link min-h-11" onClick={reconnect}>Gmail 다시 연결</WaitButton>
    </section> : monitor.error === 'unavailable' &&
      <p role="status" className="sub mb-3">새 메일을 아직 확인하지 못했어요. 잠시 후 다시 확인할게요.</p>}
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
  if (monitor.error || ['retry', 'unavailable'].includes(monitor.watch?.status ?? '')) return '새 메일을 아직 확인하지 못했어요'
  // 연결이 끊겨 있으면 확인하는 중이 아니다(다시 연결하라는 안내가 따로 뜬다). 자동 확인은 이 기기의 연결과 상관없이 돈다
  if (monitor.checking && (monitor.watch?.status === 'active' || gmailExpiresAt() > Date.now())) return '항공편 소식을 확인하고 있어요'
}

/** 서버가 보낸 '먼저 할 일' 한 줄을 일정별로 나눈다. 모양이 다르면(null) 문장 그대로 보여 준다 */
export function priorityRows(text: string) {
  const list = /^(?:결항으로 다시 확인할|새 도착 시각 전에 이미 시작되거나 마감되는) 일정: (.+)$/.exec(text)?.[1]
  const rows = list?.split(/(?<=\)) · /).map(x => /^(?:(\d\d\/\d\d) )?(\d\d:\d\d) (.+?)\((.+)\)$/.exec(x))
  return rows?.length && rows.every(m => !!m) ? rows.map(m => ({ time: [m![1], m![2]].filter(Boolean).join(' '), name: m![3], todo: m![4] })) : null
}

export function Priority({ text }: { text: string }) {
  const rows = priorityRows(text)
  if (!rows) return <p>{text}</p>
  return <ul className="divide-y divide-line">
    {rows.map(x => <li key={x.time + x.name} className="py-2.5 first:pt-0 last:pb-0">
      <b className="tabular-nums">{x.time} {x.name}</b>
      <p className="text-sub">{x.todo}</p>
    </li>)}
  </ul>
}

/** 이 소식을 믿는 근거. 서버는 등록된 발신자의 인증된 메일과 사용자가 확인한 메일만 notice로 보낸다 */
export const basis = (n: NonNullable<Monitor['notice']>) => n.user_confirmed ? '직접 확인한 정보' : '등록된 항공사 메일로 확인됨'

/** 항공사 메일 한 통의 결론 한 줄 */
export function flightHeadline(n: NonNullable<Monitor['notice']>) {
  if (n.cancelled) return `${n.flight} 결항 안내를 받았어요`
  if (n.unclear || !n.after) return `${n.flight} 변경 내용을 확인해 주세요`
  const time = n.after.slice(11, 16)
  const diff = n.before ? Date.parse(n.after) - Date.parse(n.before) : 0
  const day = n.before && n.before.slice(0, 10) !== n.after.slice(0, 10) ? `${+n.after.slice(5, 7)}월 ${+n.after.slice(8, 10)}일 ` : ''
  return diff ? `${n.flight} 도착이 ${day}${time}으로 ${diff > 0 ? '늦어졌어요' : '앞당겨졌어요'}` : `${n.flight} 도착 예정 ${time}`
}

/** brief: 도착 시각과 위험을 이미 보여 주는 화면(홈·내 일정)에서는 한 편의 지연을 되풀이하지 않는다. 자세한 안내는 루티에 둔다.
 *  items: 주의가 어느 일정의 것인지 이름을 붙인다. untitled: 접힌 줄이 이미 제목을 보여 주면 되풀이하지 않는다 */
export function FlightNotice({ monitor, skip, items = [], untitled = false, brief = false }: {
  monitor: Monitor; skip?: Monitor['notice']; items?: { id: string; name?: string }[]; untitled?: boolean; brief?: boolean
}) {
  const all = flightNotices(monitor)
  const notices = all.filter(n => n !== skip && (!brief || all.length > 1 || n.cancelled || n.unclear || !n.after))
  const status = flightStatus(monitor)
  return <>
    {!all.length && !skip && status && <p role="status" className="sub">{status}</p>}
    {notices.map(notice => {
      const listed = notice.priority ? priorityRows(notice.priority)?.length ?? 0 : 0
      const covered = listed >= Object.keys(notice.warnings ?? {}).length // 결항으로 확인할 일정이 목록에 다 있다
      const warnings = [...new Set(Object.entries(notice.warnings ?? {})
        .map(([id, text]) => ({ name: items.find(i => i.id === id)?.name, text: plainWarning(text) }))
        // 먼저 할 일 목록이 이미 짚은 '도착 전에 지나는 일정'은 되풀이하지 않는다
        .filter(w => !notice.priority || !priorityRows(notice.priority) || !(w.text.startsWith('도착 전에') || (covered && w.text.startsWith('비행기가 결항'))))
        .map(w => w.name ? `${w.name} · ${w.text}` : w.text))]
      return <section key={notice.flight_id ?? notice.flight} role="status" className="box text-sm">
      {!(untitled && notices.length === 1) && <b className="mb-2 block text-base">{flightHeadline(notice)}</b>}
      {notice.priority && <Priority text={notice.priority} />}
      {warnings.map(w => <p key={w} className="mt-1 text-warn">{w}</p>)}
      <p className="mt-2 text-[13px] text-sub">{basis(notice)}</p>
    </section>})}
  </>
}
