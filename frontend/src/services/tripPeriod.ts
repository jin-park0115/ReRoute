// 여행 기간: 새 여행을 만들 때나 메일 연결 화면에서 고르고, 예약 메일을 고를 때 서버에 보낸다.
// 예약 목록 조회와 여행 만들기가 같은 기간을 써야 같은 카드가 나온다(그래서 한곳에 둔다)

import { personal, readSession, storage } from './session'

export interface TripPeriod { start: string; end: string } // YYYY-MM-DD

// 같은 브라우저에서도 계정이 바뀌면 이전 여행 검색 기간을 가져오지 않는다.
const periodKey = () => personal ? storage + '.period.' + readSession()?.user.id : 'reroute.tripPeriod'
const MAX_DAYS = 60 // 서버(api._period)와 같은 상한

export function loadPeriod(): TripPeriod | null {
  try {
    const p = JSON.parse(localStorage.getItem(periodKey()) ?? 'null') as TripPeriod | null
    return p && periodError(p) === null ? p : null
  } catch {
    return null
  }
}

export function savePeriod(p: TripPeriod) {
  try { localStorage.setItem(periodKey(), JSON.stringify(p)) } catch { /* 저장하지 못하면 다음에 다시 고른다 */ }
}

/** 기간 없이 새 여행을 만들 때: 지난 여행의 기간으로 예약을 찾지 않게 지운다 */
export function clearPeriod() {
  try { localStorage.removeItem(periodKey()) } catch { /* 저장 공간이 막혀 있으면 지울 기간도 없다 */ }
}

/** 달력에서 날짜를 누른 뒤의 기간. 가는 날, 오는 날 순서로 채우고, 둘 다 있거나 가는 날보다 앞을 누르면 새로 시작한다 */
export function pickPeriod({ start, end }: TripPeriod, day: string): TripPeriod {
  return !start || end || day < start ? { start: day, end: '' } : { start, end: day }
}

/** 고칠 점 한 줄, 문제없으면 null */
export function periodError({ start, end }: TripPeriod): string | null {
  if (!start || !end) return '시작일과 종료일을 골라 주세요.'
  const days = (Date.parse(end) - Date.parse(start)) / 86_400_000
  if (Number.isNaN(days)) return '날짜를 다시 골라 주세요.'
  if (days < 0) return '종료일이 시작일보다 빨라요.'
  if (days > MAX_DAYS) return `여행 기간은 ${MAX_DAYS}일까지 고를 수 있어요.`
  return null
}

/** 예약 목록 조회에 붙일 검색어. 기간이 없으면 빈 글자(서버가 항공권으로 짐작) */
export function periodQuery(p = loadPeriod()) {
  return p ? `?start=${p.start}&end=${p.end}` : ''
}
