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
  const label = approved ? '승인한 경로' : '루티 추천'
  const place = (stop: Stop) => <span className="inline-flex items-center gap-1">
    {stop.point && <span className={`inline-grid size-5 shrink-0 place-items-center rounded-full text-xs text-white ${
      routePins.find(p => p.key === stop.key)?.tone === 'warn' ? 'bg-[#cc433c]' : 'bg-[#1765d9]'}`}>{stop.n}</span>}
    {stop.label}
  </span>
  const button = (old: boolean) => <button type="button" aria-pressed={old === original} onClick={() => setOriginal(old)}
    className={`flex min-h-10 flex-1 items-center justify-center gap-2 rounded-xl text-sm font-semibold ${old === original ? 'bg-white shadow-sm' : 'text-sub'}`}>
    <span className={`w-6 border-t-[3px] ${old ? 'border-dashed border-[#475569]' : 'border-[#1765d9]'}`} />
    {old ? '기존 경로' : label}
  </button>
  return <section aria-label="공항에서 숙소까지 이동 경로" className="mt-2">
    {pickup ? <div className="flex rounded-2xl bg-[#eef2f7] p-1">{button(true)}{button(false)}</div>
      : <b className="text-sm text-[#1558b9]">{label}</b>}
    <div className="mt-2 text-sm" aria-live="polite">
      <b className="flex flex-wrap items-center gap-1">{place(origin)} → {original && pickup && <>{place(pickup)} → </>}{place(destination)}</b>
      {original && pickup
        ? <p className="mt-1 text-[#ac3426]">렌터카 인수 위험 · 숙소 도착 시각과 비용 미확인</p>
        : <p className="mt-1 text-[#1558b9]">{transport} · {detail} · {approved ? '반영 완료' : '승인 전'}</p>}
    </div>
    {!approved && <div className="flex flex-wrap items-center justify-between text-sm">
      <span className="text-sub">{route.budget}</span>
      <button type="button" className="link" onClick={onOptions}>이동 방법 선택 →</button>
    </div>}
    <p className="text-xs text-sub">{!all.length ? '위치가 확인된 장소가 없어 목록만 표시해요.'
      : available ? '일정 번호와 이동 순서예요. 실제 도로와 다를 수 있어요.'
        : route.display === 'overlap' ? '같은 위치의 장소가 있어 경로선은 생략했어요.'
          : `위치 미확인 · ${stops.filter(s => !s.point).map(s => s.label).join(', ')}. 확인된 장소만 지도에 표시해요.`}</p>
    {!!all.length && <DayMap {...map} pins={all} routes={routes} />}
  </section>
}
