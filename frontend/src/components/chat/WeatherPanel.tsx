import type { ReactNode } from 'react'
import { dayLabel, hhmm } from '../../services/tripView'
import type { WeatherAnswer } from '../../services/api'
import type { Item, WeatherPanelStatus } from '../../types/records'
import { WeatherNotice } from '../common/WeatherNotice'
import { WaitButton } from '../common/ui'

/** 날씨 때문에 대화에 보여 줄 것이 있는지. 없으면 루티가 빈 화면 대신 인사한다 */
export const weatherSpeaks = (data: WeatherPanelStatus, items: Item[]) =>
  data.watches.some((w) => w.status === 'error' || w.status === 'missing' || (w.status === 'ok' && w.advice && w.recommend?.status !== 'dismissed'))
  || items.some((i) => data.asks?.includes(i.id))

/** 루티 대화에는 답이 필요한 날씨만: 위험 예보가 있는 일정(야외인지 모르면 먼저 묻는다)과 지역을 모르는 야외 일정. 예보는 서버가 30분마다 알아서 확인한다 */
export function WeatherPanel({ data, items, tz, busy, error, onChange, recommendation }: {
  data: WeatherPanelStatus; items: Item[]; tz: string; busy: boolean; error?: string
  onChange: (action: WeatherAnswer, id: string, area?: string) => Promise<boolean>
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
        {w.unclear ? <div role="group" aria-label={`${w.advice.name} 야외인지 답하기`} className="mt-1">
          <p><b>야외 일정인가요?</b> <span className="text-sm text-sub">{w.area} 예보 기준</span></p>
          <div className="mt-3 flex gap-2">
            <WaitButton className="btn-main flex-1" busy={busy} onClick={() => void onChange('outdoor', w.item_id)}>네, 야외예요</WaitButton>
            <WaitButton className="btn flex-1" busy={busy} onClick={() => void onChange('indoor', w.item_id)}>아니요, 실내예요</WaitButton>
          </div>
        </div> : status && status !== 'none' ? recommendation?.(w) : undefined}
      </WeatherNotice>
    })}
    {failed.length > 0 && <p role="status" className="sub mt-4">{failed.join(', ')} 날씨를 다시 확인하고 있어요.</p>}
    {asks.map((i) => <section key={i.id} className="box text-sm" aria-label={`${i.name} 지역 고르기`}>
      <b className="text-base">‘{i.name}’은 어느 지역인가요?</b>
      <p className="sub">{dayLabel(i.at!, tz)} {hhmm(i.at!, tz)} · 알려 주시면 날씨를 챙겨 드려요.</p>
      <form className="mt-2 flex gap-2" onSubmit={(e) => {
        e.preventDefault()
        void onChange('start', i.id, (e.currentTarget.elements.namedItem('area') as HTMLSelectElement).value)
      }}>
        <select name="area" required defaultValue="" aria-label={`${i.name} 지역`} className="field flex-1">
          <option value="" disabled>지역 선택</option>
          {data.areas.map((a) => <option key={a} value={a}>{a}</option>)}
        </select>
        <WaitButton type="submit" className="btn shrink-0" busy={busy}>알려 주기</WaitButton>
      </form>
    </section>)}
    {error && <p role="alert" className="mt-2 text-sm text-warn">{error}</p>}
  </>
}
