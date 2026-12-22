import { useEffect, useRef, useState } from 'react'
import { Siren, TriangleAlert } from 'lucide-react'

/** 바깥에서 온 소식 하나. keys가 가리키는 일 가운데 가장 늦게 온 것의 자리에 놓인다 */
export interface Arrival { keys: string[]; node: React.ReactNode }

/** 소식마다 처음 본 때의 대화 길이를 기억해, 루티가 그때 한 말처럼 대화 순서에 끼워 넣는다. 새로고침해도 자리가 그대로다 */
export function useArrivals(trip: string, list: Arrival[], length: number) {
  const [places, setPlaces] = useState<{ trip: string; at: Record<string, number>; fresh: number }>({ trip: '', at: {}, fresh: 0 })
  const keys = list.flatMap(a => a.keys)
  const signature = keys.join('\n')
  useEffect(() => {
    if (!trip) return
    const store = 'reroute.arrivals.' + trip
    setPlaces(old => {
      let at = old.trip === trip ? old.at : {}
      if (old.trip !== trip) try { at = JSON.parse(localStorage.getItem(store) ?? '{}') } catch { /* 처음부터 다시 놓는다 */ }
      const fresh = keys.filter(k => !(k in at))
      const stale = keys.filter(k => at[k] > length) // 대화를 지웠으면 지금 끝으로 옮긴다
      if (!fresh.length && !stale.length) return old.trip === trip ? old : { trip, at, fresh: 0 }
      const next = Object.fromEntries(Object.entries({ ...at, ...Object.fromEntries([...stale, ...fresh].map(k => [k, length])) }).slice(-100))
      try { localStorage.setItem(store, JSON.stringify(next)) } catch { /* 저장이 막히면 이번 화면에서만 기억한다 */ }
      return { trip, at: next, fresh: (old.trip === trip ? old.fresh : 0) + (fresh.length ? 1 : 0) }
    })
  }, [trip, signature, length])
  const ready = places.trip === trip
  return {
    /** 처음 보는 소식이 온 횟수. 전에 본 소식이 다시 나타난 것은 세지 않는다 */
    fresh: ready ? places.fresh : 0,
    count: ready ? keys.filter(k => k in places.at).length : 0,
    /** 대화의 at번째 말 바로 앞에 놓일 소식 */
    before: (at: number) => ready ? list.filter(a => a.keys.length > 0 && a.keys.some(k => k in places.at)
      && Math.min(length, Math.max(...a.keys.map(k => places.at[k] ?? 0))) === at) : [],
  }
}

/** 중요한 소식 제목 앞의 표시 */
export const AlertMark = () => <span className="grid size-7 shrink-0 place-items-center rounded-full bg-alert text-white" aria-hidden><TriangleAlert size={15} /></span>

/** 그 소식으로 옮기고 잠깐 테두리를 비춰 어디인지 알린다. 화면 읽기 프로그램도 거기서부터 읽는다 */
export function goTo(el: HTMLElement | null) {
  if (!el) return
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches
  el.focus({ preventScroll: true })
  el.scrollIntoView({ block: 'start', behavior: still ? 'instant' : 'smooth' })
  const ring = (alpha: string) => ({ boxShadow: `0 0 0 4px #ff9a9e${alpha}` })
  el.animate([ring('00'), { ...ring('b3'), offset: .2 }, { ...ring('b3'), offset: .7 }, ring('00')], { duration: 1600, delay: still ? 0 : 300 })
}

/** Slack 카드는 감지 상태를 가진 연결 시트가 그린다. 대화 속 자리만 알려 준다 */
export function Slot({ name, onSlot }: { name: string; onSlot: (name: string, el: HTMLElement | null) => void }) {
  const el = useRef<HTMLDivElement>(null)
  useEffect(() => {
    onSlot(name, el.current)
    return () => onSlot(name, null)
  }, [name, onSlot])
  return <div ref={el} />
}

const stored = <T,>(key: string, empty: T): T => { try { return JSON.parse(localStorage.getItem(key) ?? '') ?? empty } catch { return empty } }
/** 루티 대화에 이미 놓인 소식과 '확인했어요'로 넘긴 소식. 다른 화면이 같은 소식을 되풀이하지 않게 읽는다 */
export const placedKeys = (trip: string) => Object.keys(stored<Record<string, number>>('reroute.arrivals.' + trip, {}))
export const seenKeys = (trip: string) => stored<string[]>('reroute.seen.' + trip, [])

/** 급한 소식을 '확인했어요'로 넘긴 기록. 같은 항공편이라도 내용이 또 바뀌면 다시 알린다 */
export function useSeen(trip: string) {
  const store = 'reroute.seen.' + trip
  const read = () => seenKeys(trip)
  const [seen, setSeen] = useState({ store, keys: read() })
  const keys = seen.store === store ? seen.keys : read()
  return [keys, (more: string[]) => {
    const next = [...new Set([...keys, ...more])].slice(-50)
    setSeen({ store, keys: next })
    try { localStorage.setItem(store, JSON.stringify(next)) } catch { /* 저장이 막히면 이번 화면에서만 기억한다 */ }
  }] as const
}

/** 급한 소식이 풀릴 때까지 루티가 하고 있는 말. 누르면 그 소식으로 간다. 풀리면(say=null) 스르르 사라진다 */
export function SirenBubble({ say, onOpen }: { say: [string, string] | null; onOpen: () => void }) {
  const [shown, setShown] = useState(say)
  if (say && say.join() !== shown?.join()) setShown(say)
  if (!shown) return null
  return <button key={shown.join()} type="button" onClick={onOpen} disabled={!say} aria-label={`긴급 소식. ${shown.join(' ')} 눌러서 확인하기`}
    onAnimationEnd={e => { if (!say && e.target === e.currentTarget) setShown(null) }}
    className={`siren ${say ? '' : 'siren-leave'} relative mb-6 ml-1 min-h-12 rounded-[20px] bg-alert-bg py-2 pr-5 pl-3.5 text-left text-[13px] leading-snug font-bold break-keep text-ink drop-shadow-[0_2px_5px_#ff5a6438]`}>
    <svg viewBox="0 0 14 16" className="absolute bottom-1.5 -left-2 w-3.5 fill-alert-bg" aria-hidden><path d="M14 0C13 8 8 13 0 15c6 2 11 1 14-1Z" /></svg>
    <span className="absolute -top-2.5 -right-2 grid size-6 place-items-center rounded-full bg-alert text-white" aria-hidden><Siren size={14} className="siren-light" /></span>
    <span className="relative block">{shown[0]}</span><span className="relative block">{shown[1]}</span>
  </button>
}
