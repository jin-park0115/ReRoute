import type { ReactNode } from 'react'
import { dayLabel, hhmm } from '../../services/tripView'
import type { Item, WeatherPanelStatus } from '../../types/records'
import { WeatherArea } from '../common/WeatherArea'
import { WeatherNotice } from '../common/WeatherNotice'

/** 루티 대화에는 답이 필요한 날씨만: 위험 예보가 있는 일정과 지역을 모르는 야외 일정. 감지 상태는 내 일정에서 본다 */
export function WeatherPanel({ data, items, tz, busy, error, onChange, recommendation }: {
  data: WeatherPanelStatus; items: Item[]; tz: string; busy: boolean; error?: string
  onChange: (action: 'start' | 'stop', id: string, area: string) => Promise<boolean>
  recommendation?: (w: WeatherPanelStatus['watches'][number]) => ReactNode
}) {
  const asks = (data.off ?? []).filter((o) => o.ask).flatMap((ask) => {
    const item = items.find((i) => i.id === ask.item_id)
    return item?.at ? [{ ...ask, name: item.name ?? '일정', at: item.at }] : []
  })
  return <>
    {data.watches.map((w) => {
      const status = w.recommend?.status
      if (w.status !== 'ok' || !w.advice || status === 'dismissed') return null // '그대로 둘게요'를 고른 예보는 접는다
      return <WeatherNotice key={w.item_id} advice={w.advice} tz={tz} pick={status === 'ready' ? w.recommend?.card : null}
        action={<button type="button" className="link min-h-11" disabled={busy} onClick={() => void onChange('stop', w.item_id, '')}>이 일정 날씨 확인 끄기</button>}>
        {status && status !== 'none' ? recommendation?.(w) : undefined}
      </WeatherNotice>
    })}
    {asks.map((ask) => <section key={ask.item_id} className="box text-sm" aria-label={`${ask.name} 날씨 확인`}>
      <b>‘{ask.name}’은 어느 지역인가요?</b>
      <p className="sub">{dayLabel(ask.at, tz)} {hhmm(ask.at, tz)} · 알려 주시면 날씨를 살펴볼게요. 목록에 없는 곳은 아직 확인하지 못해요.</p>
      <WeatherArea name={ask.name} area={ask.area} areas={data.areas} busy={busy} label="날씨 확인"
        onStart={(area) => void onChange('start', ask.item_id, area)} />
    </section>)}
    {error && <p role="alert" className="mt-2 text-sm text-warn">{error}</p>}
  </>
}
