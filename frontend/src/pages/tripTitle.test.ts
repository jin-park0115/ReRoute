import { describe, expect, it } from 'vitest'
import { tripDates, tripTitle } from './ItineraryPage'

describe('내 일정 제목', () => {
  it('편명으로 붙은 이름과 저장 날짜는 빼고 도시 여행으로', () => {
    expect(tripTitle('제주 RR901 · 2026.12.21', 'RR901', '제주')).toBe('제주 여행')
    expect(tripTitle(null, 'RR901', '제주')).toBe('제주 여행')
  })
  it('사용자가 지은 이름은 그대로', () => {
    expect(tripTitle('가족 오사카 · 2026.12.21', 'RR901', '제주')).toBe('가족 오사카')
  })
  it('날짜는 여행 첫날부터 마지막 날까지', () => {
    const tz = 'Asia/Seoul'
    expect(tripDates('2027-01-15T10:40:00+09:00', '2027-01-16T22:00:00+09:00', tz)).toBe('1월 15일(금) – 1월 16일(토)')
    expect(tripDates('2027-01-15T10:40:00+09:00', '2027-01-15T22:00:00+09:00', tz)).toBe('1월 15일(금)')
  })
})
