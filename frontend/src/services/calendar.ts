// 달력 계산: 날짜는 모두 YYYY-MM-DD 글자로 주고받고, 시간대에 흔들리지 않게 UTC로만 센다

const DAY = 86_400_000
const ymd = (ms: number) => new Date(ms).toISOString().slice(0, 10)

export const WEEKDAYS = ['일', '월', '화', '수', '목', '금', '토']

export const addDays = (d: string, n: number) => ymd(Date.parse(d) + n * DAY)

/** 다른 달의 같은 날. 그날이 없으면 그 달의 마지막 날(1월 31일 → 2월 28일) */
export function addMonths(d: string, n: number) {
  const [y, m, day] = d.split('-').map(Number)
  return ymd(Math.min(Date.UTC(y, m - 1 + n, day), Date.UTC(y, m + n, 0)))
}

/** 그 달의 1일 앞에 비울 칸 수와 날짜들 */
export function monthOf(d: string) {
  const first = d.slice(0, 7) + '-01'
  const next = addMonths(first, 1)
  const days: string[] = []
  for (let day = first; day < next; day = addDays(day, 1)) days.push(day)
  return { blank: new Date(first).getUTCDay(), days }
}

export const monthDay = (d: string) => `${+d.slice(5, 7)}월 ${+d.slice(8, 10)}일`
/** 1월 15일 (금) */
export const dateLabel = (d: string) => `${monthDay(d)} (${WEEKDAYS[new Date(d).getUTCDay()]})`

/** 2박 3일. 같은 날이면 당일 */
export function nights(start: string, end: string) {
  const n = Math.round((Date.parse(end) - Date.parse(start)) / DAY)
  return n ? `${n}박 ${n + 1}일` : '당일'
}
