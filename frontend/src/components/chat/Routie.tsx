import { useEffect, useRef, useState, type RefObject } from 'react'
import bird from '../../assets/routie/bird.webp'
import cloud from '../../assets/routie/cloud.webp'
import mochi from '../../assets/routie/mochi.webp'
import puppy from '../../assets/routie/puppy.webp'

/**
 * 여행 비서 루티의 캐릭터. 스프라이트 시트 한 장(8칸 x 9줄, 칸 192x208)의 한 줄이 동작 하나다.
 * 시트는 ChatGPT Pets v1 규격과 같다: 왼쪽 칸부터 차례로 넘겨 움직임을 만든다.
 */
// 시안 네 가지. 쓰는 하나만 내려받는다(나머지는 빌드에 파일로만 남는다)
export const ROUTIE_SHEETS = { bird, cloud, puppy, mochi } as const
export type RoutieSheet = keyof typeof ROUTIE_SHEETS
/** 화면에는 안 보인다(모두 루티). 화면 읽기 프로그램이 넷을 구별할 때만 읽는다 */
export const ROUTIE_NAMES: Record<RoutieSheet, string> = { bird: '아기새', cloud: '구름', puppy: '강아지', mochi: '모찌' }

// 온보딩에서 고른 루티(#167). 겉모습일 뿐이라 서버가 아니라 이 기기에만 둔다
const KEY = 'routie'
const known = (v: string | null): v is RoutieSheet => !!v && Object.hasOwn(ROUTIE_SHEETS, v)
/** 주소의 ?routie=cloud(비교용)가 먼저, 다음은 고른 것, 없으면 아기새 */
export function myRoutie(): RoutieSheet {
  try {
    const asked = new URLSearchParams(window.location.search).get(KEY)
    if (known(asked)) return asked
    const saved = localStorage.getItem(KEY)
    return known(saved) ? saved : 'bird'
  } catch { return 'bird' } // 저장소를 막아 둔 브라우저
}
export function chooseRoutie(sheet: RoutieSheet) {
  try { localStorage.setItem(KEY, sheet) } catch { /* 저장하지 못하면 아기새로 나온다 */ }
}

/** 오래 머무는 동작. 대화 상태에 따라 고른다 */
export type RoutiePose = 'idle' | 'waiting' | 'running' | 'review' | 'failed'
/** 한 번만 하고 pose로 돌아오는 동작 */
export type RoutieBurst = 'waving' | 'jumping'

const ROWS: Record<RoutiePose | RoutieBurst, { row: number; frames: number; ms: number }> = {
  idle: { row: 0, frames: 6, ms: 220 }, // 숨쉬기·눈 깜빡임
  waving: { row: 3, frames: 4, ms: 160 }, // 인사
  jumping: { row: 4, frames: 5, ms: 120 }, // 답이 왔을 때
  failed: { row: 5, frames: 8, ms: 170 }, // 오류
  waiting: { row: 6, frames: 6, ms: 210 }, // 사용자 확인 기다림
  running: { row: 7, frames: 6, ms: 140 }, // 생각하는 중(달리기 아님)
  review: { row: 8, frames: 6, ms: 190 }, // 살펴보는 중
}
const CELL = { w: 192, h: 208, cols: 8, rows: 9 }

const reduced = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches

interface Props {
  pose?: RoutiePose
  /** 값이 바뀔 때마다 burst 동작을 한 번 한다(예: 새 답이 온 횟수) */
  burstKey?: number | string
  burst?: RoutieBurst
  /** 화면에 그릴 너비(px). 높이는 칸 비율을 따른다 */
  size?: number
  sheet?: RoutieSheet
  /** 움직이지 않고 서 있는다(고르는 화면에서 고르지 않은 루티) */
  still?: boolean
  /** false면 인사 없이 pose부터 한다(기다리는 화면) */
  greet?: boolean
}

export function Routie({ pose = 'idle', burst = 'jumping', burstKey, size = 80, sheet = 'bird', still = false, greet = true }: Props) {
  const [now, setNow] = useState<RoutiePose | RoutieBurst>(greet ? 'waving' : pose) // 처음 열면 인사
  const [frame, setFrame] = useState(0)
  const lastKey = useRef(burstKey)

  useEffect(() => {
    if (burstKey === lastKey.current) return
    lastKey.current = burstKey
    setNow(burst)
  }, [burstKey, burst])
  // 한 번만 하는 동작 중이 아니면 pose를 따른다
  useEffect(() => { setNow((n) => (n === 'waving' || n === 'jumping' ? n : pose)) }, [pose])

  const a = ROWS[still ? 'idle' : now]
  useEffect(() => {
    setFrame(0)
    if (still || reduced()) return
    const once = now === 'waving' || now === 'jumping'
    let f = 0
    const t = setInterval(() => {
      f += 1
      if (f < a.frames) return setFrame(f)
      if (once) setNow(pose)
      else setFrame((f = 0))
    }, a.ms)
    return () => clearInterval(t)
  }, [now, a, pose, still])

  const w = size
  const h = Math.round((size * CELL.h) / CELL.w)
  return (
    <div aria-hidden onClick={() => setNow('waving')} className={still ? undefined : 'routie-float'}
      style={{
        width: w, height: h,
        backgroundImage: `url(${ROUTIE_SHEETS[sheet]})`,
        backgroundSize: `${w * CELL.cols}px ${h * CELL.rows}px`,
        backgroundPosition: `${still ? 0 : -frame * w}px ${-a.row * h}px`,
        backgroundRepeat: 'no-repeat',
      }} />
  )
}

/** 루티 고르는 창. 대화와 설정에서 같이 쓴다. 고르면 바로 저장하고 닫는다 */
export function RoutiePicker({ ref, sheet, onPick }: {
  ref: RefObject<HTMLDialogElement | null>; sheet: RoutieSheet; onPick: (s: RoutieSheet) => void
}) {
  return (
    <dialog ref={ref} aria-label="루티 캐릭터 선택" className="fixed inset-0 m-auto w-[min(92vw,360px)] rounded-3xl bg-white p-5 text-ink shadow-xl backdrop:bg-black/40">
      <h2 className="m-0 text-center">함께할 루티를 골라 주세요</h2>
      <div className="my-3 grid grid-cols-4 gap-1">
        {(Object.keys(ROUTIE_NAMES) as RoutieSheet[]).map(id => (
          <button key={id} type="button" aria-label={ROUTIE_NAMES[id]} aria-pressed={sheet === id}
            className="grid place-items-center rounded-xl py-2 aria-pressed:bg-chosen-bg aria-pressed:ring-2 aria-pressed:ring-primary"
            onClick={() => { chooseRoutie(id); onPick(id); ref.current?.close() }}>
            <Routie sheet={id} size={56} still />
          </button>
        ))}
      </div>
      <button type="button" className="btn w-full" onClick={() => ref.current?.close()}>닫기</button>
    </dialog>
  )
}
