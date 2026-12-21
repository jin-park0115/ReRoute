// 내 일정 맨 위 지도. 키 없는 구글 지도(손으로 끌지 못하게 고정)를 깔고, 그 위에 일정 번호 핀과 점선을 직접 그린다.
// 지도 중심·확대를 우리가 정하므로 웹 메르카토르 계산으로 핀 자리를 맞출 수 있다.
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

export interface Pin { n: number; key: string; label: string; lat: number; lng: number; tone?: 'warn' | 'muted' }

const H = 260 // 기본 지도 높이. 핀은 이 칸 안에 맞춘다
export const MAP_MAX = 640
const PAD = 44 // 핀이 가장자리에 붙지 않게
const ZMIN = 1, ZMAX = 17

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
}

export function DayMap(props: MapProps) {
  const center = props.center ?? (props.pins[0] && [props.pins[0].lat, props.pins[0].lng])
  if (!center) return <div className="mt-4 grid place-items-center bg-chip text-sm text-sub" style={{ height: props.height ?? H }}>이 일정은 지도에 위치를 표시할 수 없어요</div>
  return <LocatedMap {...props} center={center} />
}

function LocatedMap({ pins, title, height = H, still, onPin, center, routes, focus, onClearFocus }: MapProps & { center: [number, number] }) {
  const box = useRef<HTMLDivElement>(null)
  const [w, setW] = useState(375)
  const [dz, setDz] = useState(0) // 손가락으로 바꾼 확대 단계
  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => setW(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // 핀이 모두 들어가는 가장 큰 확대
  let fit = pins.length ? 14 : 9
  if (pins.length > 1) {
    while (fit > ZMIN) {
      const xs = pins.map((p) => wx(p.lng, fit)), ys = pins.map((p) => wy(p.lat, fit))
      if (Math.max(...xs) - Math.min(...xs) <= w - PAD * 2 && Math.max(...ys) - Math.min(...ys) <= height - 128) break
      fit--
    }
  } else if (pins.length === 1) fit = 12
  const target = pins.find((p) => p.key === focus)
  if (target) fit = 15 // 번호를 눌렀으면 그 장소를 가까이
  useLayoutEffect(() => setDz(0), [focus])
  const z = Math.max(ZMIN, Math.min(ZMAX, fit + dz))

  // 두 손가락 확대·축소. 손을 떼면 배율을 확대 단계(2배 = 1단계)로 바꾼다
  const zRef = useRef({ z, fit })
  useLayoutEffect(() => { zRef.current = { z, fit } })
  useEffect(() => {
    const el = box.current
    if (!el) return
    let start = 0, last = 1
    const dist = (t: TouchList) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY)
    const commit = (s: number) => {
      const { z: cur, fit: f } = zRef.current
      const next = Math.max(ZMIN, Math.min(ZMAX, cur + Math.round(Math.log2(s))))
      setDz(next - f)
    }
    const onStart = (e: TouchEvent) => { if (e.touches.length === 2) { start = dist(e.touches); last = 1 } }
    const onMove = (e: TouchEvent) => {
      if (e.touches.length !== 2 || !start) return
      e.preventDefault() // 화면 전체 확대 대신 지도만
      last = dist(e.touches) / start
    }
    const onEnd = (e: TouchEvent) => { if (start && e.touches.length < 2) { commit(last); start = 0 } }
    // 노트북 터치패드의 두 손가락 벌리기는 ctrl+휠로 들어온다
    let acc = 0, timer = 0
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return
      e.preventDefault()
      acc -= e.deltaY
      clearTimeout(timer)
      timer = window.setTimeout(() => { commit(2 ** (acc / 100)); acc = 0 }, 180)
    }
    el.addEventListener('touchstart', onStart, { passive: true })
    el.addEventListener('touchmove', onMove, { passive: false })
    el.addEventListener('touchend', onEnd)
    el.addEventListener('touchcancel', onEnd)
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => {
      el.removeEventListener('touchstart', onStart)
      el.removeEventListener('touchmove', onMove)
      el.removeEventListener('touchend', onEnd)
      el.removeEventListener('touchcancel', onEnd)
      el.removeEventListener('wheel', onWheel)
      clearTimeout(timer)
    }
  }, [])

  const xs = pins.map((p) => wx(p.lng, z)), ys = pins.map((p) => wy(p.lat, z))
  const cx = target ? wx(target.lng, z) : pins.length ? (Math.min(...xs) + Math.max(...xs)) / 2 : wx(center[1], z)
  const cyBox = target ? wy(target.lat, z) : pins.length ? (Math.min(...ys) + Math.max(...ys)) / 2 : wy(center[0], z)
  const src = `https://maps.google.com/maps?hl=ko&output=embed&t=m&z=${z}&ll=${latOf(cyBox, z).toFixed(6)},${lngOf(cx, z).toFixed(6)}`
  const pts = pins.map((pin) => ({ x: w / 2 + wx(pin.lng, z) - cx, y: height / 2 - 48 + wy(pin.lat, z) - cyBox }))
  const byKey = new Map(pins.map((pin, k) => [pin.key, pts[k]]))
  const line = (keys: string[], original: boolean, focused: boolean) => {
    const points = keys.map(key => byKey.get(key))
    if (points.length < 2 || points.some(p => !p)) return null
    const coords = points.map(p => `${p!.x},${p!.y}`).join(' ')
    const width = focused ? 4 : 2.5
    const dash = original ? '6 6' : undefined
    return <g fill="none" strokeLinecap="round" strokeLinejoin="round" opacity={focused ? 1 : 0.8}>
      <polyline points={coords} stroke="white" strokeWidth={width + 2} strokeDasharray={dash} />
      <polyline points={coords} stroke={original ? '#475569' : '#1765d9'} strokeWidth={width}
        strokeDasharray={dash} />
    </g>
  }

  return (
    <div ref={box} className={`relative mt-4 touch-pan-y bg-[#e9eef0] ring-1 ring-line ${still ? '' : 'transition-[height] duration-300 ease-out'}`} style={{ height }}>
      <iframe key={src} title={title} src={src} className="absolute inset-0 h-full w-full border-0" />
      <div className="absolute inset-x-0 inset-y-12 overflow-hidden">
        <svg className="pointer-events-none absolute inset-0 h-full w-full" aria-hidden>
          {routes ? <>
            {line(routes.suggested, false, !routes.focusOriginal)}
            {line(routes.original, true, routes.focusOriginal)}
          </> : <polyline points={pts.map(point => `${point.x},${point.y}`).join(' ')} fill="none" stroke="#4a5560" strokeWidth={2.5} strokeDasharray="5 5" strokeLinecap="round" />}
        </svg>
        {pins.map((p, k) => (
          <button key={p.n} type="button" onClick={() => onPin?.(p)} aria-label={`${p.n}번 ${p.label} 일정 보기`}
            className={`absolute grid size-7 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full border-2 border-white text-[13px] font-bold text-white shadow-[0_2px_6px_rgb(0_0_0/0.3)] transition-transform active:scale-90 before:absolute before:-inset-2 before:content-[''] ${
            p.tone === 'warn' ? 'bg-[#cc433c]' : routes?.suggested.includes(p.key) ? 'bg-[#1765d9]' : p.tone === 'muted' ? 'bg-[#a9b4b9]' : 'bg-[#8b7fd6]'} ${
            p === target ? 'z-[1] scale-125 ring-4 ring-[#8b7fd6]/35' : ''}`}
            style={{ left: pts[k].x, top: pts[k].y }}>{p.n}</button>
        ))}
      </div>
      {target && onClearFocus && (
        <button type="button" onClick={onClearFocus}
          className="absolute top-3 right-3 min-h-11 rounded-full bg-white px-4 text-sm font-semibold shadow-[0_2px_6px_rgb(0_0_0/0.2)]">전체 보기</button>
      )}
    </div>
  )
}
