import { useState } from 'react'
import { checkedPoint } from '../../services/places'
import { DayMap, type MapProps, type Pin } from './DayMap'
import type { GroundRoute, Point } from './groundRoute'

type Stop = GroundRoute['origin']

// 위치가 없는 가상 숙소를 실제 지도에 찍지 않고 이동 순서만 보여 준다.
function Diagram({ compare, transport, original, missing }: { compare: boolean; transport: string; original: boolean; missing: boolean }) {
  return <div className="mt-3 rounded-2xl bg-[#f5f8fc] px-3 py-3 text-center text-xs" aria-hidden>
    <div className="grid grid-cols-[auto_1fr_auto] items-center gap-2">
      <b>공항</b>
      <div className="relative">
        <svg viewBox="0 0 200 76" preserveAspectRatio="none" className="h-20 w-full" fill="none" strokeLinecap="round">
          {compare && <path d="M4 38 Q16 12 40 12 H160 Q184 12 196 38" stroke="#475569" strokeDasharray="5 5" strokeWidth={original ? 3 : 2} />}
          <path d={compare ? 'M4 38 Q16 64 40 64 H160 Q184 64 196 38' : 'M4 38 H196'} stroke="#1765d9" strokeWidth={original ? 2 : 3} />
          <circle cx="4" cy="38" r="4" fill="#1765d9" /><circle cx="196" cy="38" r="4" fill="#1765d9" />
        </svg>
        {compare && <b className="absolute top-0 left-1/2 -translate-x-1/2 rounded-full bg-[#ffe6e1] px-2 py-1 whitespace-nowrap text-[#ac3426]">렌터카 인수 위험</b>}
        <b className={`absolute left-1/2 -translate-x-1/2 rounded-full bg-[#deedff] px-2 py-1 whitespace-nowrap text-[#1558b9] ${compare ? 'bottom-0' : 'top-1/2 -translate-y-1/2'}`}>{transport}</b>
      </div>
      <b>숙소</b>
    </div>
    <p className="mt-2 text-sub">{missing ? '위치 미확인' : '같은 위치의 장소가 있어요'} · 장소 순서만 표시해요.</p>
  </div>
}

function MissingLocations({ stops, apply }: { stops: Stop[]; apply: (points: Record<string, Point>) => void }) {
  const [error, setError] = useState('')
  return <details className="mt-2 text-sm">
    <summary className="cursor-pointer py-1 text-primary">좌표를 입력해 지도에서 보기</summary>
    <form onSubmit={e => {
      e.preventDefault()
      const data = new FormData(e.currentTarget)
      const points: Record<string, Point> = {}
      for (const stop of stops) {
        const parts = String(data.get(stop.key)).split(',').map(s => s.trim())
        const [latitude, longitude] = parts.map(Number)
        const point = checkedPoint(latitude, longitude)
        if (parts.length !== 2 || !parts.every(s => /^-?\d+(\.\d+)?$/.test(s)) || !point) {
          setError(`${stop.label}의 위도, 경도를 확인해 주세요.`)
          return
        }
        points[stop.key] = point
      }
      apply(points)
    }}>
      <p className="my-2 text-xs text-sub">Google 지도에 표시할 위치예요. 이 화면에서만 사용하며 여행에 저장하지 않아요.</p>
      {stops.map(stop => <label key={stop.key} className="mb-2 block">{stop.label}
        <input className="mt-1 block w-full rounded-xl border border-line px-3 py-2 text-base" name={stop.key}
          autoComplete="off" required placeholder="위도, 경도" />
      </label>)}
      {error && <p role="alert" className="mb-2 text-[#ac3426]">{error}</p>}
      <button className="rounded-xl bg-primary px-4 py-2 text-white">지도에 표시</button>
    </form>
  </details>
}

export function RouteMap({ route, pins, onOptions, ...map }: MapProps & { route: GroundRoute; onOptions: () => void }) {
  const [original, setOriginal] = useState(false)
  const [manual, setManual] = useState<Record<string, Point>>({})
  const { origin, pickup, destination, approved, transport, detail } = route
  const stops = pickup ? [origin, pickup, destination] : [origin, destination]
  const missing = stops.filter(stop => !stop.point && !manual[stop.key])
  const routePins = stops.flatMap((stop): Pin[] => {
    const point = stop.point ?? manual[stop.key]
    if (!point) return []
    const current = pins.find(p => p.key === stop.key)
    return [{ ...stop, lat: point[0], lng: point[1], tone: stop === pickup ? 'warn' : current?.tone }]
  })
  const all = [...pins.filter(p => !routePins.some(s => s.key === p.key)), ...routePins]
  const distinct = new Set(routePins.map(p => `${p.lat},${p.lng}`)).size === routePins.length
  const available = !missing.length && distinct
  const routes = {
    original: available && pickup ? stops.map(p => p.key) : [],
    suggested: available ? [origin.key, destination.key] : [],
    focusOriginal: original,
  }
  const label = approved ? '승인한 경로' : '루티 추천'
  const place = (stop: Stop) => <span className="inline-flex items-center gap-1">
    {available && <span className={`inline-grid size-5 shrink-0 place-items-center rounded-full text-xs text-white ${
      routePins.find(p => p.key === stop.key)?.tone === 'warn' ? 'bg-[#cc433c]' : 'bg-[#1765d9]'}`}>{stop.n}</span>}
    {stop.label}
  </span>
  const button = (old: boolean) => <button type="button" aria-pressed={old === original} onClick={() => setOriginal(old)}
    className={`flex min-h-10 flex-1 items-center justify-center gap-2 rounded-xl text-sm font-semibold ${old === original ? 'bg-white shadow-sm' : 'text-sub'}`}>
    <span className={`w-6 border-t-[3px] ${old ? 'border-dashed border-[#475569]' : 'border-[#1765d9]'}`} />
    {old ? '기존 경로' : label}
  </button>
  return <section aria-label="공항에서 숙소까지 이동 경로" className="mt-4">
    {pickup ? <div className="flex rounded-2xl bg-[#eef2f7] p-1">{button(true)}{button(false)}</div>
      : <b className="text-sm text-[#1558b9]">{label}</b>}
    <div className="mt-3 text-sm" aria-live="polite">
      <b className="flex flex-wrap items-center gap-1">{place(origin)} → {original && pickup && <>{place(pickup)} → </>}{place(destination)}</b>
      {original && pickup
        ? <p className="mt-1 text-[#ac3426]">렌터카 인수 위험 · 숙소 도착 시각과 비용 미확인</p>
        : <p className="mt-1 text-[#1558b9]">{transport} · {detail} · {approved ? '반영 완료' : '승인 전'}</p>}
    </div>
    {!approved && <div className="flex flex-wrap items-center justify-between text-sm">
      <span className="text-sub">{route.budget}</span>
      <button type="button" className="link" onClick={onOptions}>이동 방법 선택 →</button>
    </div>}
    {!available && <Diagram compare={!!pickup} transport={transport} original={original} missing={!!missing.length} />}
    {missing.length > 0 && <MissingLocations stops={missing} apply={setManual} />}
    {Object.keys(manual).length > 0 && <button type="button" className="mt-2 text-sm text-primary" onClick={() => setManual({})}>입력한 좌표 지우기</button>}
    {available && <p className="mt-1 text-xs text-sub">숫자는 일정 번호예요. 선은 이동 순서만 나타내요. 실제 도로와 다를 수 있어요.</p>}
    {!!all.length && <DayMap key={available ? 'located' : 'partial'} {...map} pins={all} routes={routes} />}
  </section>
}
