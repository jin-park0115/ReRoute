import { useState } from 'react'
import { ChevronRight, Link2, X } from 'lucide-react'
import type { OnboardingTrip } from '../../services/api'
import { connectionStatus } from './Connections'

/** 연결이 빠져 소식을 못 받는 상태를 한 줄로 알린다. 다 연결됐거나 이 여행에서 쓸 수 없는 서비스면 null */
export function connectHint(trip: OnboardingTrip | null, now = Date.now()) {
  if (!trip?.instance_id || trip.expires_at) return null
  const on = connectionStatus(trip, now)
  const watch = trip.gmail_monitor?.watch?.status
  const gmail = !on.Gmail && watch !== 'active' && watch !== 'retry'
  if (gmail && trip.gmail_monitor) return { kind: 'broken', text: 'Gmail 연결이 끊겨 항공편 소식을 받지 못하고 있어요', action: '다시 연결' } as const
  const slack = !!trip.slack?.live && !on.Slack
  if (gmail && slack) return { kind: 'both', text: 'Gmail·Slack을 연결하면 바뀐 소식을 바로 알려 드려요', action: '연결하기' } as const
  if (gmail) return { kind: 'gmail', text: 'Gmail을 연결하면 항공편 변경을 바로 알려 드려요', action: '연결하기' } as const
  if (slack) return { kind: 'slack', text: 'Slack을 연결하면 대화에서 바뀐 약속을 찾아 드려요', action: '연결하기' } as const
  return null
}

const KEY = 'reroute.connectHint.closed'
/** missing: 연결이 다 될 때까지 아이콘에 남는 점. hint: 화면 위 안내 줄. 닫으면 그 여행에서는 안내 줄만 사라진다. 쓰던 연결이 끊긴 안내는 닫을 수 없다 */
export function useConnectHint(trip: OnboardingTrip | null) {
  const [closed, setClosed] = useState(() => { try { return localStorage.getItem(KEY) ?? '' } catch { return '' } })
  const found = connectHint(trip)
  const id = trip?.instance_id ?? ''
  if (!found) return { missing: false, hint: null }
  if (found.kind !== 'broken' && closed.split(' ').includes(id)) return { missing: true, hint: null }
  return { missing: true, hint: { ...found, close: found.kind === 'broken' ? undefined : () => {
    const next = `${closed} ${id}`.trim()
    setClosed(next)
    try { localStorage.setItem(KEY, next) } catch { /* 저장이 막힌 브라우저에서는 이번에만 닫힌다 */ }
  } } }
}

export function ConnectHint({ hint, onOpen }: { hint: NonNullable<ReturnType<typeof useConnectHint>['hint']>; onOpen: () => void }) {
  return <section aria-label="연결 안내" className="mb-3 flex items-center rounded-2xl bg-warn-bg text-sm text-warn">
    <button type="button" onClick={onOpen} className="flex min-h-12 min-w-0 flex-1 items-center gap-2.5 py-2.5 pl-4 text-left font-medium leading-snug">
      <Link2 size={18} className="shrink-0" aria-hidden />
      <span className="min-w-0 flex-1">{hint.text}</span>
      <b className="flex shrink-0 items-center pr-3">{hint.action}<ChevronRight size={15} aria-hidden /></b>
    </button>
    {hint.close && <button type="button" onClick={hint.close} aria-label="연결 안내 닫기" className="grid size-11 shrink-0 place-items-center"><X size={17} aria-hidden /></button>}
  </section>
}
