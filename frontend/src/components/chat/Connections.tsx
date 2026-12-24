// 연결 관리 시트의 Gmail·Slack 연동 상태. Gmail 토글은 감지를 쓸 수 있는 여행에서 '앱을 닫아도 지연·결항 확인'을 켜고 끈다
import { useState, type ReactNode } from 'react'
import { Hash, Mail } from 'lucide-react'
import { gmailExpiresAt, googleRedirect } from '../../services/googleAuth'
import { getTrip, gmailWatch, type OnboardingTrip } from '../../services/api'
import { WaitButton } from '../common/ui'

const NAMES = ['Gmail', 'Slack'] as const
const ABOUT = {
  Gmail: '예약 메일을 불러오고, 항공편이 늦어지거나 취소되면 알려 드려요.',
  Slack: '함께 가는 사람들과의 대화에서 바뀐 약속을 찾아 드려요.',
}

/** Gmail: Gmail로 만든 여행이고 탭의 권한이 살아 있을 때. Slack: 내 계정이 연결됐거나 실제 방을 감지할 때 */
export function connectionStatus(trip: OnboardingTrip | null, now = Date.now()) {
  const monitor = trip?.gmail_monitor
  const slack = trip?.slack
  return {
    Gmail: !!monitor && monitor.error !== 'reconnect' && gmailExpiresAt() > now,
    Slack: !!slack && (!!slack.connected || (slack.live && slack.active)),
  }
}

/** gmail·slack: 각 서비스 설명 아래에 붙는 다시 연결·방 고르기 같은 조작 */
export function Connections({ status, trip, onUpdate, gmail, slack }: {
  status: Record<(typeof NAMES)[number], boolean>; trip?: OnboardingTrip | null; onUpdate?: (trip: OnboardingTrip) => void
  gmail?: ReactNode; slack?: ReactNode
}) {
  const [asking, setAsking] = useState(false) // 자동 확인을 켜기 전 동의 내용
  const watch = trip?.gmail_monitor?.watch
  const tripId = trip?.instance_id
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const watching = watch?.status === 'active' || watch?.status === 'retry'

  async function change(stop: boolean) {
    if (!tripId || !onUpdate) return
    setBusy(true)
    setFailed(false)
    try {
      if (stop) {
        await gmailWatch(tripId, true)
        const next = await getTrip()
        if (next.instance_id === tripId) onUpdate(next)
        setAsking(false)
      } else {
        location.assign(await googleRedirect(location.origin, true, 'trip', undefined, tripId))
      }
    } catch { setFailed(true) }
    finally { setBusy(false) }
  }

  const auto = !!watch && !!tripId && (
    <div className="mt-4 border-t border-line pt-2">
      <label className="flex min-h-12 cursor-pointer items-center justify-between gap-3 text-[15px] font-medium">
        앱을 닫아도 항공편 확인
        <input type="checkbox" role="switch" checked={watching} aria-checked={watching} aria-busy={(busy && watching) || undefined} disabled={busy || !onUpdate || watch.status === 'unavailable'}
          aria-expanded={watching ? undefined : asking} className="switch"
          onChange={() => { if (watching) void change(true); else setAsking(!asking) }} />
      </label>
      {watching && <p className="sub mt-0">{busy ? '끄고 있어요.' : watch.status === 'retry' ? '메일을 다시 확인하고 있어요.' : '지연되거나 결항되면 루티 대화에 알려 드려요. 끄면 저장한 권한도 지워요.'}</p>}
      {watch.status === 'unavailable' && <p className="sub mt-0">지금은 켤 수 있는지 확인하지 못했어요. 잠시 뒤 다시 열어 주세요.</p>}
      {watch.status === 'reconnect' && <p className="sub mt-0 text-warn">권한이 만료됐어요. 다시 켜 주세요.</p>}
      {!watching && watch.status !== 'unavailable' && (
        <div hidden={!asking} className="fade-in mt-2 text-sm">
          <p>메일함을 읽는 권한을 암호화해 최대 7일간 보관해요. 끄면 바로 지워요.</p>
          <WaitButton className="btn-main mt-3 w-full" busy={busy} disabled={!onUpdate} onClick={() => change(false)}>동의하고 Google에서 켜기</WaitButton>
          <details className="fold mt-1"><summary>권한과 AI 사용 자세히</summary><ul className="list-disc space-y-1.5 pl-5 text-sub">
            <li>메일함 전체를 읽는 권한으로 이 여행의 항공편 변경 메일만 찾아요.</li>
            <li>확인 결과도 함께 보관해요. 로그아웃해도 계속 확인하고, 끄거나 여행을 종료하면 지워요.</li>
            <li>먼저 할 일을 정할 때 바뀐 시각이나 결항 문구, 일정의 종류·시각·중요도, 수하물과 여유 시간 설정을 AI에 보낼 수 있어요. 메일 원문은 저장하지 않아요.</li>
            <li>예약을 바꾸거나 메일을 보내지 않아요.</li>
          </ul></details>
        </div>
      )}
      {failed && <p role="alert" className="mt-2 text-sm text-warn">설정을 바꾸지 못했어요. 잠시 뒤 다시 시도해 주세요.</p>}
    </div>
  )

  return <>{NAMES.map(name => {
    const Icon = name === 'Gmail' ? Mail : Hash
    return (
      <section key={name} aria-label={name} className="border-b border-line py-5 last:border-0">
        <div className="flex items-center gap-3">
          <span className="grid size-10 flex-none place-items-center rounded-full bg-icon-bg text-icon"><Icon size={19} aria-hidden /></span>
          <h3 className="flex-1 text-base font-bold" lang="en">{name}</h3>
          <span className={`badge ${status[name] ? 'ok' : 'neutral'}`}>{status[name] ? '연결됨' : '연결 안 됨'}</span>
        </div>
        <p className="sub mt-2">{ABOUT[name]}</p>
        {name === 'Gmail' ? <>{gmail}{auto}</> : slack}
      </section>
    )
  })}</>
}
