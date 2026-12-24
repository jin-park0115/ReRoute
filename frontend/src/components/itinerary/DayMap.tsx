// 내 일정 맨 위 지도. 오픈스트리트맵 바탕을 Leaflet으로 띄워 끌기·두 손가락·휠·두 번 누르기를 그대로 쓰고,
// 일정 번호 핀과 일정 사이 도로 경로를 지도 위에 그린다(지도가 움직여도 함께 움직인다).
import 'leaflet/dist/leaflet.css'
import type { LayerGroup, Map as LeafletMap } from 'leaflet'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

export interface Pin { n: number; key: string; label: string; lat: number; lng: number; tone?: 'warn' | 'muted' }

const H = 260 // 기본 지도 높이
export const MAP_MAX = 640
const PAD = 44 // 핀이 가장자리에 붙지 않게
const ZMIN = 3, ZMAX = 18

const wx = (lng: number, z: number) => ((lng + 180) / 360) * 256 * 2 ** z
const wy = (lat: number, z: number) => {
  const s = Math.sin((lat * Math.PI) / 180)
  return (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * 256 * 2 ** z
}
const lngOf = (x: number, z: number) => (x / (256 * 2 ** z)) * 360 - 180
const latOf = (y: number, z: number) => {
  const n = Math.PI - (2 * Math.PI * y) / (256 * 2 ** z)
  return (180 / Math.PI) * Math.atan(Math.sinh(n))
}

export interface MapProps {
  pins: Pin[]; title: string; height?: number; still?: boolean; center?: [number, number]
  onPin?: (pin: Pin) => void
  routes?: { original: string[]; suggested: string[]; focusOriginal: boolean }
  focus?: string | null // 시간표 번호를 눌러 가까이 볼 일정
  onClearFocus?: () => void
  paths?: ([number, number][] | null)[] // paths[k]: k번째 핀 → 다음 핀 도로 좌표. 없으면(null) 선을 긋지 않는다
}

export function DayMap(props: MapProps) {
  const center = props.center ?? (props.pins[0] && [props.pins[0].lat, props.pins[0].lng])
  if (!center) return <div className="mt-4 grid place-items-center bg-chip text-sm text-sub" style={{ height: props.height ?? H }}>지도에 표시할 장소가 없어요</div>
  return <LocatedMap {...props} center={center} />
}

/** 처음 보일 중심·확대: 핀이 모두 들어가는 가장 큰 확대. 번호를 눌렀으면 그 장소를 가까이 */
export function initialView(pins: Pin[], w: number, height: number, center: [number, number], focus?: string | null) {
  const target = pins.find((p) => p.key === focus)
  if (target) return { center: [target.lat, target.lng] as [number, number], zoom: 15 }
  if (pins.length < 2) return { center, zoom: pins.length ? 13 : 9 }
  let z = 15
  while (z > ZMIN) {
    const xs = pins.map((p) => wx(p.lng, z)), ys = pins.map((p) => wy(p.lat, z))
    if (Math.max(...xs) - Math.min(...xs) <= w - PAD * 2 && Math.max(...ys) - Math.min(...ys) <= height - PAD * 2) break
    z--
  }
  const xs = pins.map((p) => wx(p.lng, z)), ys = pins.map((p) => wy(p.lat, z))
  return { center: [latOf((Math.min(...ys) + Math.max(...ys)) / 2, z), lngOf((Math.min(...xs) + Math.max(...xs)) / 2, z)] as [number, number], zoom: z }
}

const PIN = 'grid size-7 place-items-center rounded-full border-2 border-white text-[13px] font-bold text-white shadow-[0_2px_6px_rgb(0_0_0/0.3)]'
const pinColor = (p: Pin, routes?: MapProps['routes']) =>
  p.tone === 'warn' ? 'bg-[#d02b35]' : routes?.suggested.includes(p.key) ? 'bg-[#1765d9]' : p.tone === 'muted' ? 'bg-[#7d8b91]' : 'bg-[#7568c9]'

function LocatedMap(props: MapProps & { center: [number, number] }) {
  const { pins, title, height = H, still, onPin, center, routes, focus, onClearFocus, paths } = props
  const box = useRef<HTMLDivElement>(null)
  const map = useRef<LeafletMap | null>(null)
  const layer = useRef<LayerGroup | null>(null)
  const [ready, setReady] = useState(false)
  const [w, setW] = useState(375)
  const latest = useRef(props)
  const seen = useRef(new Set<string>()) // 이미 보여 준 핀은 다시 그려도 떨어지지 않는다
  useLayoutEffect(() => { latest.current = props })
  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => setW(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  const view = initialView(pins, w, height, center, focus)

  // 지도는 한 번만 만든다(날짜를 바꾸면 화면이 key로 새로 연다). 라이브러리는 화면에서만 읽는다
  useEffect(() => {
    let live = true
    import('leaflet').then((L) => {
      if (!live || !box.current) return
      const { center: c, zoom } = initialView(latest.current.pins, box.current.clientWidth, height, center, latest.current.focus)
      const m = L.map(box.current, { zoomControl: false, attributionControl: false, minZoom: ZMIN, maxZoom: ZMAX }).setView(c, zoom)
      // ponytail: OSM 공용 타일(키 없음). 사용자가 많아지면 정책상 유료 타일(카카오·MapTiler 등)로 바꾼다
      // 페이지는 no-referrer지만 OSM은 출처 없는 타일 요청을 403으로 막는다: 타일에만 사이트 주소(origin)를 보낸다
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, referrerPolicy: 'origin' }).addTo(m)
      map.current = m
      layer.current = L.layerGroup().addTo(m)
      setReady(true)
    })
    return () => { live = false; map.current?.remove(); map.current = null }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 핀·선 다시 그리기
  useEffect(() => {
    const group = layer.current
    if (!ready || !group) return
    import('leaflet').then((L) => {
      group.clearLayers()
      const at = new Map(pins.map((p) => [p.key, [p.lat, p.lng] as [number, number]]))
      const straight = (keys: string[], original: boolean, focused: boolean) => {
        const pts = keys.map((k) => at.get(k))
        if (pts.length < 2 || pts.some((p) => !p)) return
        L.polyline(pts as [number, number][], { color: 'white', weight: (focused ? 4 : 2.5) + 3, opacity: focused ? 1 : 0.8 }).addTo(group)
        L.polyline(pts as [number, number][], { color: original ? '#475569' : '#1765d9', weight: focused ? 4 : 2.5,
          dashArray: original ? '6 6' : undefined, opacity: focused ? 1 : 0.8 }).addTo(group)
      }
      if (routes) {
        straight(routes.suggested, false, !routes.focusOriginal)
        straight(routes.original, true, routes.focusOriginal)
      } else {
        // 실제 도로를 따라 가는 경로만 그린다. 찾지 못한 구간은 직선으로 대신하지 않는다
        for (const path of paths ?? []) {
          if (!path || path.length < 2) continue
          L.polyline(path, { color: 'white', weight: 7, opacity: 0.9 }).addTo(group)
          L.polyline(path, { color: '#7568c9', weight: 4 }).addTo(group)
        }
      }
      for (const p of pins) {
        const big = p.key === focus
        const fresh = !seen.current.has(p.key)
        seen.current.add(p.key)
        L.marker([p.lat, p.lng], {
          keyboard: false, zIndexOffset: big ? 1000 : 0,
          icon: L.divIcon({ className: '', iconSize: [28, 28], iconAnchor: [14, 14],
            html: `<span class="${PIN} ${pinColor(p, routes)} ${big ? 'scale-125 ring-4 ring-[#8b7fd6]/35' : ''} ${fresh ? 'pin-drop' : ''}">${p.n}</span>` }),
        }).on('click', () => latest.current.onPin?.(p)).addTo(group)
      }
    })
  }, [ready, pins, routes, paths, focus])

  // 비동기 검색·후보 선택으로 위치가 바뀌면 새 핀까지 보이게 한다.
  // 경로만 갱신되거나 상위 화면이 다시 그려질 때 사용자의 확대·이동은 유지한다.
  const locationKey = JSON.stringify(pins.map(p => [p.lat, p.lng]))
  useEffect(() => {
    if (!ready || !map.current || !box.current) return
    const v = initialView(pins, box.current.clientWidth, height, center, focus)
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) map.current.setView(v.center, v.zoom, { animate: false })
    else map.current.flyTo(v.center, v.zoom, { duration: 0.6 })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus, ready, locationKey])
  useEffect(() => { map.current?.invalidateSize() }, [height])

  return (
    <div className={`relative isolate mt-4 overflow-hidden rounded-[20px] ring-1 ring-line ${still ? '' : 'transition-[height] duration-300 ease-out'}`} style={{ height }}>
      <div ref={box} role="region" aria-label={title} data-view={`${view.center[0].toFixed(6)},${view.center[1].toFixed(6)},${view.zoom}`}
        data-original={routes && routes.original.length > 1 ? routes.original.join(' ') : undefined}
        data-suggested={routes && routes.suggested.length > 1 ? routes.suggested.join(' ') : undefined}
        className="absolute inset-0 z-0 bg-[#e9eef0]" />
      {/* 화면 낭독·키보드용 핀 목록(지도 핀과 같은 동작) */}
      <ul className="sr-only">
        {pins.map((p) => <li key={p.key}><button type="button" onClick={() => onPin?.(p)}>{`${p.n}번 ${p.label} 일정 보기`}</button></li>)}
      </ul>
      <div className="absolute right-3 bottom-3 z-[400] flex flex-col overflow-hidden rounded-xl bg-white shadow-[0_2px_6px_rgb(0_0_0/0.2)]">
        <button type="button" aria-label="지도 확대" onClick={() => map.current?.zoomIn()} className="grid size-11 place-items-center border-b border-line text-xl">+</button>
        <button type="button" aria-label="지도 축소" onClick={() => map.current?.zoomOut()} className="grid size-11 place-items-center text-xl">−</button>
      </div>
      <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer"
        className="absolute bottom-1 left-1.5 z-[400] rounded bg-white/80 px-1 text-[11px] text-ink">© OpenStreetMap</a>
      {focus && pins.some((p) => p.key === focus) && onClearFocus && (
        <button type="button" onClick={onClearFocus}
          className="absolute top-3 right-3 z-[400] min-h-11 rounded-full bg-white px-4 text-sm font-semibold shadow-[0_2px_6px_rgb(0_0_0/0.2)]">전체 보기</button>
      )}
    </div>
  )
}
