import { useEffect, useRef, useState } from 'react'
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
}

export function Routie({ pose = 'idle', burst = 'jumping', burstKey, size = 80, sheet = 'bird' }: Props) {
  const [now, setNow] = useState<RoutiePose | RoutieBurst>('waving') // 처음 열면 인사
  const [frame, setFrame] = useState(0)
  const lastKey = useRef(burstKey)

  useEffect(() => {
    if (burstKey === lastKey.current) return
    lastKey.current = burstKey
    setNow(burst)
  }, [burstKey, burst])
  // 한 번만 하는 동작 중이 아니면 pose를 따른다
  useEffect(() => { setNow((n) => (n === 'waving' || n === 'jumping' ? n : pose)) }, [pose])

  const a = ROWS[now]
  useEffect(() => {
    setFrame(0)
    if (reduced()) return
    const once = now === 'waving' || now === 'jumping'
    let f = 0
    const t = setInterval(() => {
      f += 1
      if (f < a.frames) return setFrame(f)
      if (once) setNow(pose)
      else setFrame((f = 0))
    }, a.ms)
    return () => clearInterval(t)
  }, [now, a, pose])

  const w = size
  const h = Math.round((size * CELL.h) / CELL.w)
  return (
    <div aria-hidden onClick={() => setNow('waving')} className="routie-float"
      style={{
        width: w, height: h,
        backgroundImage: `url(${ROUTIE_SHEETS[sheet]})`,
        backgroundSize: `${w * CELL.cols}px ${h * CELL.rows}px`,
        backgroundPosition: `${-frame * w}px ${-a.row * h}px`,
        backgroundRepeat: 'no-repeat',
      }} />
  )
}
