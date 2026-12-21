// 루티 화면 위쪽의 Gmail·Slack 연동 상태. 토글은 상태만 보여 준다(연결·해제는 예약 화면과 Slack 패널에서)
import { Info } from 'lucide-react'
import { gmailExpiresAt } from '../../services/googleAuth'
import type { OnboardingTrip } from '../../services/api'

const TEXT = {
  Gmail: ['Gmail이 연동돼 있어요. 항공사·예약 메일을 읽어 일정 변동을 알려 드려요.',
    'Gmail이 연동돼 있지 않아요. 예약 화면에서 Gmail을 연결하면 메일 소식을 반영해요.'],
  Slack: ['Slack 그룹 DM이 연동돼 있어요. 감지 중인 대화에서 일정 변경 합의를 찾아요.',
    'Slack이 연동돼 있지 않아요. 아래 Slack 패널에서 내 계정을 연결할 수 있어요.'],
} as const

/** Gmail: Gmail로 만든 여행이고 탭의 권한이 살아 있을 때. Slack: 내 계정이 연결됐거나 실제 방을 감지할 때 */
export function connectionStatus(trip: OnboardingTrip | null, now = Date.now()) {
  const monitor = trip?.gmail_monitor
  const slack = trip?.slack
  return {
    Gmail: !!monitor && monitor.error !== 'reconnect' && gmailExpiresAt() > now,
    Slack: !!slack && (!!slack.connected || (slack.live && slack.active)),
  }
}

export function Connections({ status }: { status: Record<keyof typeof TEXT, boolean> }) {
  return (
    <ul className="absolute top-0 left-[21px] space-y-1 text-xs text-sub max-[370px]:left-3.5">
      {(Object.keys(TEXT) as (keyof typeof TEXT)[]).map(name => {
        const on = status[name]
        const id = `connection-${name}`
        return (
          <li key={name} className="flex items-center gap-1.5">
            <span className="w-9 font-semibold" lang="en">{name}</span>
            <span role="img" aria-label={`${name} ${on ? '연동됨' : '연동 안 됨'}`}
              className={`relative h-4 w-7 rounded-full transition-colors ${on ? 'bg-primary' : 'bg-field'}`}>
              <span className={`absolute top-0.5 size-3 rounded-full bg-white shadow transition-all ${on ? 'left-3.5' : 'left-0.5'}`} />
            </span>
            <button type="button" popoverTarget={id} aria-label={`${name} 연동 안내`}
              className="grid size-6 place-items-center text-mute">
              <Info size={14} aria-hidden />
            </button>
            <p id={id} popover="auto" className="m-auto max-w-[260px] rounded-xl border border-field bg-white px-3 py-2 text-sm text-ink shadow-lg">
              {TEXT[name][on ? 0 : 1]}
            </p>
          </li>
        )
      })}
    </ul>
  )
}
