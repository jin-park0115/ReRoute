import { useEffect, useRef, useState } from 'react'
import { getSlackWatch, type OnboardingTrip, type SlackStatus } from '../../services/api'
import { newCall, urgentCall, type Call } from '../../services/news'
import type { WeatherPanelStatus } from '../../types/records'
import { placedKeys, seenKeys } from './arrivals'

/** 루티 화면 밖에서 온 내 여행 소식. Slack은 루티 화면이 닫혀 있는 동안 여기서 대신 확인한다 */
export function useOutsideCall(trip: OnboardingTrip | null, live: WeatherPanelStatus | undefined, inChat: boolean): Call | null {
  const [slack, setSlack] = useState<{ id?: string; status?: SlackStatus }>({})
  const id = trip?.instance_id
  const watching = !!id && !trip?.expires_at && !!trip?.slack?.active && !inChat
  useEffect(() => {
    if (!watching) return
    let on = true
    let running = false
    const check = () => {
      if (running || document.hidden) return
      running = true
      getSlackWatch().then(status => { if (on) setSlack({ id, status }) }, () => undefined) // 다음 확인에서 다시 본다
        .finally(() => { running = false })
    }
    check()
    const timer = window.setInterval(check, 15000)
    return () => { on = false; clearInterval(timer) }
  }, [watching, id])
  if (!trip || inChat) return null
  const store = trip.instance_id ?? trip.trip_id ?? ''
  return urgentCall(trip, seenKeys(store)) ?? newCall(trip, slack.id === id ? slack.status ?? trip.slack : trip.slack, live, placedKeys(store))
}

/** 새 소식이 오면 말풍선을 몇 초만 띄운다. 같은 소식은 화면을 옮겨도 다시 띄우지 않고, 뱃지는 볼 때까지 남는다 */
export function useFlash(call: Call | null, ms = 5000) {
  const [shown, setShown] = useState('')
  const last = useRef('')
  const key = call?.key ?? ''
  useEffect(() => {
    if (!key || key === last.current) return
    last.current = key
    setShown(key)
    const timer = window.setTimeout(() => setShown(''), ms)
    return () => { clearTimeout(timer); setShown('') }
  }, [key, ms])
  return !!key && shown === key
}

/** 동그란 루티 버튼 바로 위의 말풍선. 누르면 루티로 간다 */
export function RoutieCall({ call, onOpen }: { call: Call; onOpen: () => void }) {
  const tone = call.urgent ? 'bg-alert-bg' : 'bg-[#dcf6ef]'
  return <div className="pointer-events-none absolute inset-x-0 bottom-[92px] z-10 flex justify-center">
    <button type="button" onClick={onOpen} aria-label={`${call.urgent ? '긴급 소식' : '새 소식'}. ${call.say.join(' ')} 루티에서 확인하기`}
      className={`tab-call pointer-events-auto relative min-h-11 rounded-full px-4 text-sm font-bold text-ink shadow-[0_3px_12px_#12333340] ${tone}`}>
      {call.say.join(' ')}
      <span aria-hidden className={`absolute -bottom-1 left-1/2 size-3 -translate-x-1/2 rotate-45 rounded-[2px] ${tone}`} />
    </button>
  </div>
}
