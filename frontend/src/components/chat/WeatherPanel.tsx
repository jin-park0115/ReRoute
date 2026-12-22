import { CloudRain } from 'lucide-react'
import type { ReactNode } from 'react'
import { dayLabel, hhmm } from '../../services/tripView'
import type { Item, WeatherPanelStatus } from '../../types/records'
import { WeatherNotice } from '../common/WeatherNotice'

const STATUS = {
  checking: '예보를 확인하고 있어요.',
  waiting: '시작 7일 전부터 예보를 확인해요.',
  missing: '시간대 예보가 일부 비어 있어요. 다음 조회 때 다시 확인해요.',
  error: '예보를 가져오지 못했어요. 잠시 뒤 자동으로 다시 확인해요.',
}

export function WeatherPanel({ data, items, tz, busy, error, onChange, recommendation }: {
  data: WeatherPanelStatus; items: Item[]; tz: string; busy: boolean; error?: string
  onChange: (action: 'start' | 'stop', id: string, area: string) => Promise<boolean>
  recommendation?: (w: WeatherPanelStatus['watches'][number]) => ReactNode
}) {
  const asks = (data.asks ?? []).flatMap((ask) => {
    const item = items.find((i) => i.id === ask.item_id)
    return item?.at ? [{ ...ask, name: item.name, at: item.at }] : []
  })
  if (!data.watches.length && !asks.length && !data.history.length) return null
  return (
    <section className="box" aria-label="야외 일정 자동 감지">
      <div className="flex items-center gap-2">
        <CloudRain size={18} className="text-primary" aria-hidden />
        <b>야외 일정 기상 예보</b>
      </div>
      <p className="sub">여행이 열려 있는 동안 야외 일정을 자동으로 살펴봐요. 비나 강풍 예보가 있으면 알려 드려요.</p>
      <div aria-live="polite">
        {data.watches.map((w) => {
          const item = items.find((i) => i.id === w.item_id)
          if (!item?.at) return null
          return <div key={w.item_id} id={`weather-${w.item_id}`} className="mt-3 scroll-mt-20 border-t border-field pt-3 text-sm">
            <div className="flex items-center justify-between gap-3">
              <b>{item.name} · {w.area}</b>
              <button type="button" className="link shrink-0" disabled={busy}
                onClick={() => void onChange('stop', w.item_id, '')}>감지 중지</button>
            </div>
            <p>{dayLabel(item.at, tz)} {hhmm(item.at, tz)}</p>
            {w.status !== 'ok' ? <p className="sub">{STATUS[w.status]}</p>
              : w.advice ? <>{recommendation?.(w)}<WeatherNotice advice={w.advice} tz={tz} recommended={w.recommend?.status === 'ready'} /></>
                : <p className="mt-1">강수 확률 최대 <b>{w.peak_pct}%</b> · 알림 기준 미만</p>}
            {w.checked && <p className="sub">마지막 조회 {dayLabel(w.checked, tz)} {hhmm(w.checked, tz)}</p>}
          </div>
        })}
      </div>
      {error && <p role="alert" className="mt-2 text-sm text-warn">{error}</p>}
      {asks.map((ask) => <form key={`${ask.item_id}-${ask.area}`} className="mt-3 border-t border-field pt-3 text-sm"
        onSubmit={(e) => { e.preventDefault(); void onChange('start', ask.item_id, String(new FormData(e.currentTarget).get('area'))) }}>
        <b>{ask.name}</b>
        <p>{dayLabel(ask.at, tz)} {hhmm(ask.at, tz)}</p>
        <p className="sub">{ask.area ? '날씨 확인을 꺼 둔 일정이에요.' : '어느 지역인지 알려 주시면 날씨를 살펴볼게요. 목록에 없는 지역은 아직 확인하지 못해요.'}</p>
        <div className="mt-2 flex gap-2">
          <select name="area" required defaultValue={ask.area ?? ''} aria-label={`${ask.name} 지역`} className="min-h-11 min-w-0 flex-1 rounded-xl border border-field px-2">
            <option value="" disabled>지역 선택</option>
            {data.areas.map((a) => <option key={a} value={a}>{a}</option>)}
          </select>
          <button type="submit" className="link min-h-11 shrink-0" disabled={busy}>{ask.area ? '다시 켜기' : '날씨 확인'}</button>
        </div>
      </form>)}
      {data.history.length > 0 && <details className="mt-3 text-sm">
        <summary className="cursor-pointer">최근 예보 판단 기록</summary>
        {[...data.history].reverse().map((row) => <div key={row.event_id} className="mt-2 border-t border-field pt-2">
          <p>{dayLabel(row.at, tz)} {hhmm(row.at, tz)} · {row.reason}</p>
          <p className="sub whitespace-pre-line">{row.body}</p>
        </div>)}
      </details>}
      {!data.watches.some(w => w.status === 'ok' && w.advice) && <p className="mt-3 text-xs text-sub">
        <a className="underline" href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>
        {' · '}<a className="underline" href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>
        {' · 시간대별 예보에서 최댓값 계산'}
      </p>}
    </section>
  )
}
