import { createContext, useContext } from 'react'

/** 이 여행의 일정 이름. 루티 화면이 채우면 대화와 카드에서 굵게 보인다 */
export const PlaceNames = createContext<string[]>([])

// 값: 시각·기간·금액. 'A → B', 'A에서 B로'는 바뀐 B만. 말: 일정 이름·편명·먼저 할 일
const VALUE = String.raw`\b\d{1,2}:\d{2}(?:\s*[~–-]\s*\d{1,2}:\d{2})?(?!\d|\s*[~–-]\s*\d|\s*→|에서 )|\d+분 (?:전|여유)|\d[\d,]*(?:만)? ?원`
const TODO = String.raw`(?:먼저|꼭|미리) [가-힣 ]{0,14}(?:주세요|하세요)|(?:문의|연락)(?:해 주세요|하세요)`
// 놓치면 안 되는 말(빨강): 바뀐 뒤의 시각, 결항, 모자란 시간, 늦음. 다른 강조와 따로 센다
const URGENT = String.raw`(?<=(?:→|\d에서) )(?:\d\d/\d\d )?\d{1,2}:\d{2}|결항(?= 소식|됐|돼|되었|$)|\d+분 부족|맞추기 어려워요|지키기 어려워요|늦을 수 있어요`
const PER_SENTENCE = 2 // 다 굵으면 아무것도 안 보인다

/** 서버 글자는 바꾸지 않고 중요한 말만 굵게 한다. **…**는 서버가 고른 강조라 세지 않는다 */
export function Emphasis({ text }: { text: string }) {
  const names = [...new Set(useContext(PlaceNames))].filter(n => n.length > 1).sort((a, b) => b.length - a.length)
    .map(n => n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const pattern = new RegExp(String.raw`(\*\*[^*\n]+\*\*)|(['‘"“][^'‘’"“”\n]{1,80}['’"”])|(${URGENT})|(${VALUE})|(${[...names, String.raw`\b[A-Z]{2}\d{3,4}\b`, TODO].join('|')})`, 'g')
  const out: React.ReactNode[] = []
  let at = 0
  let used = 0
  for (const m of text.matchAll(pattern)) {
    const between = text.slice(at, m.index)
    if (/[.!?]\s|\n/.test(between)) used = 0
    // 따옴표 안은 남의 말이나 말하기 예시라 그대로 둔다. 일정 이름만 감싼 것은 굵게 한다
    if (m[2] && !names.some(n => new RegExp(`^${n}$`).test(m[2].slice(1, -1)))) continue
    const free = m[1] || m[3]
    if (!free && used >= PER_SENTENCE) continue
    out.push(between, m[1] ? <strong key={m.index}>{m[1].slice(2, -2)}</strong>
      : m[3] ? <strong key={m.index} className="text-warn">{m[3]}</strong>
        : m[4] ? <strong key={m.index}>{m[4]}</strong> : <b key={m.index}>{m[2] ?? m[5]}</b>)
    if (!free) used++
    at = m.index + m[0].length
  }
  return <>{out}{text.slice(at)}</>
}
