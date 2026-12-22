// 연결 관리 시트의 Gmail·Slack 연동 상태. Gmail 토글은 감지를 쓸 수 있는 여행에서 '앱을 닫아도 지연·결항 확인'을 켜고 끈다
import { useState } from 'react'
import { Info } from 'lucide-react'
import { gmailExpiresAt, googleRedirect } from '../../services/googleAuth'
import { getTrip, gmailWatch, type OnboardingTrip } from '../../services/api'

const TEXT = {
  Gmail: ['Gmail이 연동돼 있어요. 항공사·예약 메일을 읽어 일정 변동을 알려 드려요.',
    'Gmail이 연동돼 있지 않아요. 예약 화면에서 Gmail을 연결하면 메일 소식을 반영해요.'],
  Slack: ['Slack 그룹 DM이 연동돼 있어요. 감지 중인 대화에서 일정 변경 합의를 찾아요.',
    'Slack이 연동돼 있지 않아요. 아래 Slack 패널에서 내 계정을 연결할 수 있어요.'],
} as const

const WATCH_INFO = '토글을 켜면 앱을 닫아도 서버가 이 여행 항공편의 지연·결항 메일을 확인하고, 생기면 루티 채팅에 알려 드려요. 끄면 감지를 멈추고 저장한 권한을 지워요.'

/** 누른 버튼 바로 아래에 말풍선처럼 띄운다(기본 popover는 화면 가운데). 화면 밖으로 나가지 않게 좌우를 맞춘다 */
function near(button: HTMLElement, id: string, width: number) {
  const pop = document.getElementById(id)
  if (!pop) return
  const r = button.getBoundingClientRect()
  const below = innerHeight - r.bottom - 14
  const above = r.top - 14
  const up = below < 320 && above > below
  pop.style.maxHeight = `${Math.max(80, up ? above : below)}px`
  pop.style.overflowY = 'auto'
  pop.style.top = up ? 'auto' : `${r.bottom + 6}px`
  pop.style.bottom = up ? `${innerHeight - r.top + 6}px` : 'auto'
  pop.style.left = `${Math.max(8, Math.min(r.left - 12, innerWidth - width - 8))}px`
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

export function Connections({ status, trip, onUpdate }: {
  status: Record<keyof typeof TEXT, boolean>; trip?: OnboardingTrip | null; onUpdate?: (trip: OnboardingTrip) => void
}) {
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
        document.getElementById('gmail-watch')?.hidePopover()
      } else {
        location.assign(await googleRedirect(location.origin, true, 'trip', undefined, tripId))
      }
    } catch { setFailed(true) }
    finally { setBusy(false) }
  }

  return (<>
    <ul className="divide-y divide-line text-sm">
      {(Object.keys(TEXT) as (keyof typeof TEXT)[]).map(name => {
        const control = name === 'Gmail' && !!watch && !!tripId
        const on = control ? watching : status[name]
        const id = `connection-${name}`
        const knob = <span className={`absolute top-0.5 size-3 rounded-full bg-white shadow transition-all ${on ? 'left-3.5' : 'left-0.5'}`} />
        const track = `relative h-4 w-7 rounded-full transition-colors ${on ? 'bg-primary' : 'bg-field'}`
        return (
          <li key={name} className="flex min-h-14 items-center gap-1.5">
            <span className="font-bold" lang="en">{name}</span>
            <span className="ml-auto text-xs text-sub">{control ? '앱을 닫아도 자동 감지' : on ? '연결됨' : '미연결'}</span>
            {control
              ? <button type="button" role="switch" aria-checked={on} aria-label="앱을 닫아도 지연·결항 확인" popoverTarget="gmail-watch"
                  onClick={e => near(e.currentTarget, 'gmail-watch', 300)}
                  disabled={busy || !onUpdate} className={`${track} before:absolute before:-inset-3.5`}>{knob}</button>
              : <span role="img" aria-label={`${name} ${on ? '연동됨' : '연동 안 됨'}`} className="sr-only" />}
            <button type="button" popoverTarget={id} aria-label={`${name} 연동 안내`} onClick={e => near(e.currentTarget, id, 260)}
              className="grid size-10 place-items-center text-mute">
              <Info size={17} aria-hidden />
            </button>
            <p id={id} popover="auto" className="inset-auto m-0 w-max max-w-[260px] rounded-xl border border-field bg-white px-3 py-2 text-sm text-ink shadow-lg">
              {TEXT[name][status[name] ? 0 : 1]}
              {control && <><br /><br />{WATCH_INFO}</>}
            </p>
          </li>
        )
      })}
    </ul>
      {watch && tripId && (
        <div id="gmail-watch" popover="auto" aria-label="앱을 닫아도 지연·결항 확인"
          className="inset-auto m-0 max-w-[300px] space-y-2 rounded-xl border border-field bg-white px-4 py-3 text-sm text-ink shadow-lg">
          {watching ? <>
            <b>{watch.status === 'retry' ? '자동 감지를 다시 시도하고 있어요' : '지연·결항 메일 자동 감지 중'}</b>
            <p>앱을 닫아도 확인하고, 생기면 루티 채팅에 알려 드려요.</p>
            <button type="button" className="link min-h-11" disabled={busy} onClick={() => change(true)}>감지 중지 및 저장 권한 삭제</button>
          </> : watch.status === 'unavailable' ? (
            <b>자동 감지 상태를 확인하지 못했어요. 잠시 후 다시 확인할게요.</b>
          ) : <>
            <b>앱을 닫아도 지연·결항 확인하기</b>
            {watch.status === 'reconnect' && <p>자동 감지 권한이 만료됐어요. 다시 동의해 주세요.</p>}
            <p>이 여행의 항공편 변경을 확인하기 위해 Gmail 갱신 토큰과 감지 결과를 암호화해 Supabase에 최대 7일간 보관해요. 로그아웃 후에도 확인하며, 감지를 중지하거나 여행을 종료하면 저장한 권한을 삭제해요.</p>
            <p>메일함 전체 읽기 권한으로 변경 메일을 검색해요. 대응 순서를 정할 때 변경 시각 또는 결항 문구, 일정 종류·시각·필수 여부, 수하물과 여유 시간 설정을 AI에 보낼 수 있어요. 메일 원문은 저장하지 않아요. 예약을 변경하거나 메일을 보내지 않아요.</p>
            <button type="button" className="link min-h-11" disabled={busy} onClick={() => change(false)}>동의하고 Google에서 연결</button>
          </>}
          {failed && <p role="alert">감지 상태를 바꾸지 못했어요. 잠시 후 다시 시도해 주세요.</p>}
        </div>
      )}
  </>)
}
