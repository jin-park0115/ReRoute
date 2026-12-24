import { flushSync } from 'react-dom'

export type Move = 'next' | 'prev' | 'push' | 'pop' | 'rise'
const TABS = ['home', 'chat', 'itinerary']

/** 탭끼리는 누른 탭 쪽으로 밀리고, 안쪽 화면은 들어갔다가 되돌아 나온다. 같은 화면이면 움직이지 않는다 */
export function moveKind(from: string, to: string): Move | null {
  if (from === to) return null
  const [a, b] = [TABS.indexOf(from), TABS.indexOf(to)]
  if (b < 0) return 'push'
  return a < 0 ? 'pop' : b > a ? 'next' : 'prev'
}

let running: ViewTransition | undefined
/** 화면을 바꾸며 움직임을 준다(모양은 index.css의 '페이지 전환').
 *  지원하지 않는 브라우저와 '동작 줄이기'에서는 바로 바꾼다 */
export function move(kind: Move | null, update: () => void) {
  if (!kind || !('startViewTransition' in document) || matchMedia('(prefers-reduced-motion: reduce)').matches) return update()
  const root = document.documentElement
  root.dataset.move = kind
  root.style.setProperty('--left-at', `${-window.scrollY}px`) // 내려 보던 화면은 보던 자리에서 나간다
  const mine = running = document.startViewTransition(() => {
    flushSync(update) // 새 화면이 바로 그려지고, 데이터도 움직임을 기다리지 않고 부른다
    // 화면이 처음 열릴 때의 옅은 나타남은 겹치면 흐릿해져서 끝내 둔다
    document.querySelectorAll('.page .fade-in').forEach((el) => el.getAnimations().forEach((a) => a.finish()))
  })
  mine.ready.catch(() => undefined) // 움직이는 중에 다른 탭을 누르면 앞의 움직임은 건너뛴다
  void mine.finished.finally(() => { if (running === mine) delete root.dataset.move })
}
