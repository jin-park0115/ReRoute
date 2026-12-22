import { CloudRain } from 'lucide-react'
import { useState, type ReactNode } from 'react'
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
  const [selected, setSelected] = useState('')
  const [area, setArea] = useState('')

  async function change(action: 'start' | 'stop', id: string) {
    if (await onChange(action, id, action === 'start' ? area : '')) {
      setSelected('')
      setArea('')
    }
  }

  const candidates = items.filter((i) => ['appointment', 'ticket'].includes(i.type) &&
    i.at && Date.parse(i.at) > Date.parse(data.now) && i.status !== 'cancelled' &&
    !data.watches.some((w) => w.item_id === i.id))
  return (
    <section className="box" aria-label="야외 일정 자동 감지">
      <div className="flex items-center gap-2">
        <CloudRain size={18} className="text-primary" aria-hidden />
        <b>야외 일정 기상 예보</b>
      </div>
      <p className="sub">7일 이내 야외 일정을 30분마다 확인해요. 강수 확률 60% 이상이거나 강수량·풍속·돌풍이 기준을 넘으면 알려 드려요.</p>
      <div aria-live="polite">
        {data.watches.map((w) => {
          const item = items.find((i) => i.id === w.item_id)
          if (!item?.at) return null
          return <div key={w.item_id} id={`weather-${w.item_id}`} className="mt-3 scroll-mt-20 border-t border-field pt-3 text-sm">
            <div className="flex items-center justify-between gap-3">
              <b>{item.name} · {w.area}</b>
              <button type="button" className="link shrink-0" disabled={busy}
                onClick={() => void change('stop', w.item_id)}>감지 중지</button>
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
      {candidates.length ? (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer font-semibold text-primary">야외 일정 감지 설정</summary>
          <label className="mt-3 block">야외 일정
            <select value={selected} onChange={(e) => setSelected(e.target.value)} className="mt-1 min-h-11 w-full rounded-xl border border-field px-2">
              <option value="">일정 선택</option>
              {candidates.map((i) => <option key={i.id} value={i.id}>{i.name} · {dayLabel(i.at!, tz)} {hhmm(i.at!, tz)}</option>)}
            </select>
          </label>
          <label className="mt-3 block">예보 지역
            <select value={area} onChange={(e) => setArea(e.target.value)} className="mt-1 min-h-11 w-full rounded-xl border border-field px-2">
              <option value="">지역 선택</option>
              {data.areas.map((a) => <option key={a} value={a}>{a}</option>)}
            </select>
          </label>
          <p className="sub">지역의 대표 좌표만 Open-Meteo에 보내요. 이 서버에서 여행이 열려 있는 동안 감지해요.</p>
          <button type="button" className="primary mt-3" disabled={busy || !area || !candidates.some((i) => i.id === selected)}
            onClick={() => void change('start', selected)}>자동 감지 시작</button>
        </details>
      ) : !data.watches.length && <p className="sub">먼저 앞으로의 야외 일정을 추가해 주세요.</p>}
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
