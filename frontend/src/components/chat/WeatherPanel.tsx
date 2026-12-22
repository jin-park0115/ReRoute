import type { ReactNode } from 'react'
import { dayLabel, hhmm } from '../../services/tripView'
import type { Item, WeatherPanelStatus } from '../../types/records'
import { WeatherNotice } from '../common/WeatherNotice'

/** 루티 대화에는 답이 필요한 날씨만: 위험 예보가 있는 일정과 지역을 모르는 야외 일정. 예보는 서버가 30분마다 알아서 확인한다 */
export function WeatherPanel({ data, items, tz, busy, error, onChange, recommendation }: {
  data: WeatherPanelStatus; items: Item[]; tz: string; busy: boolean; error?: string
  onChange: (id: string, area: string) => Promise<boolean>
  recommendation?: (w: WeatherPanelStatus['watches'][number]) => ReactNode
}) {
  const asks = items.filter((i) => data.asks?.includes(i.id))
  const failed = data.watches.filter((w) => w.status === 'error' || w.status === 'missing')
    .map((w) => items.find((i) => i.id === w.item_id)?.name ?? '일정')
  return <>
    {data.watches.map((w) => {
      const status = w.recommend?.status
      if (w.status !== 'ok' || !w.advice || status === 'dismissed') return null // '그대로 둘게요'를 고른 예보는 접는다
      return <WeatherNotice key={w.item_id} advice={w.advice} tz={tz} pick={status === 'ready' ? w.recommend?.card : null}>
        {status && status !== 'none' ? recommendation?.(w) : undefined}
      </WeatherNotice>
    })}
    {failed.length > 0 && <p className="box text-sm">{failed.join(', ')} · 예보를 다 받지 못해 다시 확인하고 있어요.</p>}
    {asks.map((i) => <section key={i.id} className="box text-sm" aria-label={`${i.name} 지역 고르기`}>
      <b>‘{i.name}’은 어느 지역인가요?</b>
      <p className="sub">{dayLabel(i.at!, tz)} {hhmm(i.at!, tz)} · 알려 주시면 날씨를 계속 살펴볼게요.</p>
      <form className="mt-2 flex gap-2" onSubmit={(e) => {
        e.preventDefault()
        void onChange(i.id, (e.currentTarget.elements.namedItem('area') as HTMLSelectElement).value)
      }}>
        <select name="area" required defaultValue="" aria-label={`${i.name} 지역`} className="min-h-11 min-w-0 flex-1 rounded-xl border border-field px-2">
          <option value="" disabled>지역 선택</option>
          {data.areas.map((a) => <option key={a} value={a}>{a}</option>)}
        </select>
        <button type="submit" className="link min-h-11 shrink-0" disabled={busy}>알려 주기</button>
      </form>
    </section>)}
    {error && <p role="alert" className="mt-2 text-sm text-warn">{error}</p>}
  </>
}
