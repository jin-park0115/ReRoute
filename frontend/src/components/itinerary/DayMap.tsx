// 내 일정 맨 위 지도. 키 없는 구글 지도(손으로 끌지 못하게 고정)를 깔고, 그 위에 일정 번호 핀과 점선을 직접 그린다.
// 지도 중심·확대를 우리가 정하므로 웹 메르카토르 계산으로 핀 자리를 맞출 수 있다.
// 두 손가락으로 벌리거나 오므리면 그동안은 그림을 늘려 보여 주고, 손을 떼면 그 확대 단계로 지도를 다시 불러온다
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

export interface Pin { n: number; key: string; label: string; lat: number; lng: number; tone?: 'warn' | 'muted' }

const H = 260 // 기본 지도 높이. 핀은 이 칸 안에 맞춘다
export const MAP_MAX = 640 // 시트를 끝까지 내렸을 때 지도 최대 높이. 지도는 이 높이로 그려 두고 아래를 잘라 보인다
const CUT = 64 // 구글 embed 왼쪽 위 장소 카드를 가리려고 위로 밀어 올리는 높이
const PAD = 44 // 핀이 가장자리에 붙지 않게
const ZMIN = 7, ZMAX = 17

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

const JEJU = { lat: 33.38, lng: 126.55 }

export function DayMap({ pins, title, height = H, still, onPin }: {
  pins: Pin[]; title: string; height?: number; still?: boolean
  onPin?: (pin: Pin) => void // 번호 핀을 누르면 그 일정으로
}) {
  const box = useRef<HTMLDivElement>(null)
  const [w, setW] = useState(375)
  const [dz, setDz] = useState(0) // 손가락으로 바꾼 확대 단계
  const [scale, setScale] = useState(1) // 손가락을 벌리는 동안의 미리보기 배율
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
    while (fit > 8) {
      const xs = pins.map((p) => wx(p.lng, fit)), ys = pins.map((p) => wy(p.lat, fit))
      if (Math.max(...xs) - Math.min(...xs) <= w - PAD * 2 && Math.max(...ys) - Math.min(...ys) <= H - PAD * 2) break
      fit--
    }
  } else if (pins.length === 1) fit = 12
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
      setScale(1)
    }
    const onStart = (e: TouchEvent) => { if (e.touches.length === 2) { start = dist(e.touches); last = 1 } }
    const onMove = (e: TouchEvent) => {
      if (e.touches.length !== 2 || !start) return
      e.preventDefault() // 화면 전체 확대 대신 지도만
      last = dist(e.touches) / start
      setScale(last)
    }
    const onEnd = (e: TouchEvent) => { if (start && e.touches.length < 2) { commit(last); start = 0 } }
    // 노트북 터치패드의 두 손가락 벌리기는 ctrl+휠로 들어온다
    let acc = 0, timer = 0
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return
      e.preventDefault()
      acc -= e.deltaY
      setScale(2 ** (acc / 100))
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
  const cx = pins.length ? (Math.min(...xs) + Math.max(...xs)) / 2 : wx(JEJU.lng, z)
  const cyBox = pins.length ? (Math.min(...ys) + Math.max(...ys)) / 2 : wy(JEJU.lat, z)
  // 안쪽 판(MAP_MAX 높이)은 위에 붙어 있어 시트를 내려도 지도는 제자리에 있고 아래쪽이 더 드러난다.
  // 핀 묶음의 중심은 판 위쪽 H 칸의 가운데(target).
  // iframe은 CUT만큼 위로 올라가 있어 그 중심은 (MAP_MAX-CUT)/2. 두 자리 차이만큼 지도 중심을 옮긴다
  const target = H / 2
  const cy = cyBox + (MAP_MAX - CUT) / 2 - target
  const src = `https://maps.google.com/maps?hl=ko&output=embed&t=m&z=${z}&ll=${latOf(cy, z).toFixed(6)},${lngOf(cx, z).toFixed(6)}`
  // 미리보기 배율은 핀 묶음 중심(w/2, target)을 기준으로 늘린다. 핀 동그라미 크기는 그대로
  const at = (p: Pin) => ({
    x: w / 2 + (wx(p.lng, z) - cx) * scale,
    y: target + (wy(p.lat, z) - cyBox) * scale,
  })
  const pts = pins.map(at)
  // 새 지도가 다 불러와질 때까지 앞 지도를 (새 확대에 맞게 늘려서) 보여 줘 회색 깜빡임을 없앤다
  const [shown, setShown] = useState({ src, z })
  const frame = (s: string, zoom: number, extra: string, onLoad?: () => void) => (
    <iframe key={s} title={title} src={s} tabIndex={-1} aria-hidden onLoad={onLoad}
      className={`pointer-events-none absolute inset-x-0 w-full border-0 ${extra}`}
      style={{ top: -CUT, height: MAP_MAX + CUT, transformOrigin: `${w / 2}px ${target + CUT}px`,
        transform: `scale(${scale * 2 ** (z - zoom)})` }} />
  )

  return (
    <div ref={box} className={`relative mt-4 touch-pan-y overflow-hidden rounded-[22px] bg-[#e9eef0] ring-1 ring-line ${still ? '' : 'transition-[height] duration-300 ease-out'}`} style={{ height }}>
      <div className="absolute inset-x-0 top-0" style={{ height: MAP_MAX }}>
        {shown.src !== src && frame(shown.src, shown.z, '')}
        {frame(src, z, shown.src === src ? '' : 'opacity-0', () => setShown({ src, z }))}
        <svg className="pointer-events-none absolute inset-0" width={w} height={MAP_MAX} aria-hidden>
          <polyline points={pts.map((p) => `${p.x},${p.y}`).join(' ')} fill="none" stroke="#4a5560" strokeWidth={2.5} strokeDasharray="5 5" strokeLinecap="round" />
        </svg>
        {pins.map((p, k) => (
          <button key={p.n} type="button" onClick={() => onPin?.(p)} aria-label={`${p.n}번 ${p.label} 일정 보기`}
            className={`absolute grid size-7 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full border-2 border-white text-[13px] font-bold text-white shadow-[0_2px_6px_rgb(0_0_0/0.3)] transition-transform active:scale-90 before:absolute before:-inset-2 before:content-[''] ${
            p.tone === 'warn' ? 'bg-[#ef7b6b]' : p.tone === 'muted' ? 'bg-[#a9b4b9]' : 'bg-[#8b7fd6]'}`}
            style={{ left: pts[k].x, top: pts[k].y }}>{p.n}</button>
        ))}
      </div>
      {height < MAP_MAX - 8 && (
        <small className="pointer-events-none absolute bottom-6 left-3 z-[1] rounded bg-white/80 px-1 text-[10px] text-sub">지도 데이터 © Google</small>
      )}
      <div className="pointer-events-none absolute inset-x-0 bottom-0 h-6 bg-gradient-to-t from-white/70 to-transparent" aria-hidden />
    </div>
  )
}
