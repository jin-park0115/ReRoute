import { useState } from 'react'
import { DayMap, type MapProps, type Pin } from './DayMap'
import type { GroundRoute } from './groundRoute'

type Stop = GroundRoute['origin']

export function RouteMap({ route, pins, onOptions, ...map }: MapProps & { route: GroundRoute; onOptions: () => void }) {
  const [original, setOriginal] = useState(false)
  const { origin, pickup, destination, approved, transport, detail } = route
  const stops = pickup ? [origin, pickup, destination] : [origin, destination]
  const available = route.display === 'map'
  const routePins = stops.flatMap((stop): Pin[] => {
    const point = stop.point
    if (!point) return []
    const current = pins.find(p => p.key === stop.key)
    return [{ ...stop, lat: point[0], lng: point[1], tone: stop === pickup ? 'warn' : current?.tone }]
  })
  const all = [...pins.filter(p => !routePins.some(s => s.key === p.key)), ...routePins]
  const routes = {
    original: available && pickup ? stops.map(p => p.key) : [],
    suggested: available ? [origin.key, destination.key] : [],
    focusOriginal: original,
  }
  const label = approved ? '바꾼 경로' : '루티 추천'
  const place = (stop: Stop) => <span className="inline-flex items-center gap-1">
    {stop.point && <span className={`inline-grid size-5 shrink-0 place-items-center rounded-full text-xs text-white ${
      routePins.find(p => p.key === stop.key)?.tone === 'warn' ? 'bg-[#d02b35]' : 'bg-[#1765d9]'}`}>{stop.n}</span>}
    {stop.label}
  </span>
  const button = (old: boolean) => <button type="button" aria-pressed={old === original} onClick={() => setOriginal(old)}
    className={`flex min-h-11 flex-1 items-center justify-center gap-2 rounded-xl text-sm font-semibold ${old === original ? 'bg-white shadow-sm' : 'text-sub'}`}>
    <span className={`w-6 border-t-[3px] ${old ? 'border-dashed border-[#475569]' : 'border-[#1765d9]'}`} />
    {old ? '기존 경로' : label}
  </button>
  return <section aria-label="공항에서 숙소까지 이동 경로" className="mt-2">
    {pickup ? <div className="flex rounded-2xl bg-[#eef2f7] p-1">{button(true)}{button(false)}</div>
      : <b className="text-sm text-[#1558b9]">{label}</b>}
    <div className="mt-2 text-sm" aria-live="polite">
      <b className="flex flex-wrap items-center gap-1">{place(origin)} → {original && pickup && <>{place(pickup)} → </>}{place(destination)}</b>
      {original && pickup
        ? <p className="mt-1 text-warn">렌터카를 제시간에 받기 어려워요. 숙소 도착 시각과 비용은 아직 알 수 없어요.</p>
        : <p className="mt-1 text-[#1558b9]">{transport} · {detail} · {approved ? '일정에 반영했어요' : '아직 반영 전'}</p>}
    </div>
    {!approved && <div className="flex flex-wrap items-center justify-between text-sm">
      <span className="text-sub">{route.budget}</span>
      <button type="button" className="link" onClick={onOptions}>이동 방법 선택 →</button>
    </div>}
    <p className="text-[13px] text-sub">{!all.length ? '장소 위치를 찾지 못해 목록만 보여 드려요.'
      : available ? '이동 순서를 이은 선이에요. 실제 도로와 다를 수 있어요.'
        : route.display === 'overlap' ? '가까운 장소가 겹쳐 있어요.'
          : `${stops.filter(s => !s.point).map(s => s.label).join(', ')} 위치를 찾지 못해 지도에 없어요.`}</p>
    {!!all.length && <DayMap {...map} pins={all} routes={routes} />}
  </section>
}
