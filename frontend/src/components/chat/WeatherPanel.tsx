import { CloudRain } from 'lucide-react'
import { useEffect, useState } from 'react'
import { readWeather, watchWeather, type WeatherPanelStatus } from '../../services/api'
import { dayLabel, hhmm } from '../../services/tripView'
import type { Item } from '../../types/records'
import { WeatherNotice } from '../common/WeatherNotice'

const STATUS = {
  checking: '예보를 확인하고 있어요.',
  waiting: '시작 7일 전부터 예보를 확인해요.',
  missing: '시간대 예보가 일부 비어 있어요. 다음 조회 때 다시 확인해요.',
  error: '예보를 가져오지 못했어요. 잠시 뒤 자동으로 다시 확인해요.',
}

export function WeatherPanel({ initial, items, tz, busy }: {
  initial: WeatherPanelStatus; items: Item[]; tz: string; busy: boolean
}) {
  const [data, setData] = useState(initial)
  const [selected, setSelected] = useState('')
  const [area, setArea] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { setData(initial) }, [initial])

  // 서버에서 감지한 결과만 읽는다. 브라우저에서 날씨 API를 호출하지 않는다.
  useEffect(() => {
    if (busy || saving || !data.watches.length) return
    let cancelled = false
    let reading = false
    const refresh = async () => {
      if (reading) return
      reading = true
      try {
        const latest = await readWeather()
        if (!cancelled) { setData(latest); setError('') }
      } catch {
        if (!cancelled) setError('최근 감지 상태를 확인하지 못했어요.')
      } finally { reading = false }
    }
    const delay = data.watches.some((w) => w.status === 'checking') && !error ? 2500 : 30000
    const timer = window.setInterval(refresh, delay)
    return () => { cancelled = true; window.clearInterval(timer) }
  }, [data, busy, saving, error])

  async function change(action: 'start' | 'stop', id: string) {
    setSaving(true)
    setError('')
    try {
      setData(await watchWeather(action, id, action === 'start' ? area : ''))
      setSelected('')
      setArea('')
    } catch (e) {
      setError(e instanceof Error ? e.message : '감지 설정을 저장하지 못했어요.')
    } finally { setSaving(false) }
  }

  const candidates = items.filter((i) => ['appointment', 'ticket'].includes(i.type) &&
    i.at && Date.parse(i.at) > Date.parse(data.now) && i.status !== 'cancelled' &&
    !data.watches.some((w) => w.item_id === i.id))
  return (
    <section className="box" aria-label="야외 일정 자동 감지">
      <div className="flex items-center gap-2">
        <CloudRain size={18} className="text-primary" aria-hidden />
        <b>야외 일정 비 예보</b>
      </div>
      <p className="sub">7일 이내 일정은 30분마다 확인하고 강수 확률이 60% 이상이면 알려 드려요.</p>
      <div aria-live="polite">
        {data.watches.map((w) => {
          const item = items.find((i) => i.id === w.item_id)
          if (!item?.at) return null
          return <div key={w.item_id} className="mt-3 border-t border-field pt-3 text-sm">
            <div className="flex items-center justify-between gap-3">
              <b>{item.name} · {w.area}</b>
              <button type="button" className="link shrink-0" disabled={busy || saving}
                onClick={() => void change('stop', w.item_id)}>감지 중지</button>
            </div>
            <p>{dayLabel(item.at, tz)} {hhmm(item.at, tz)}</p>
            {w.status !== 'ok' ? <p className="sub">{STATUS[w.status]}</p>
              : w.advice ? <WeatherNotice advice={w.advice} tz={tz} />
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
          <button type="button" className="primary mt-3" disabled={busy || saving || !area || !candidates.some((i) => i.id === selected)}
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
      <p className="mt-3 text-xs text-sub">
        <a className="underline" href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>
        {' · '}<a className="underline" href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>
        {' · 시간대별 예보에서 최댓값 계산'}
      </p>
    </section>
  )
}
