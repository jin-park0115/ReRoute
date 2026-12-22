import { describe, expect, it } from 'vitest'
import { periodError, periodQuery } from './tripPeriod'

describe('여행 기간', () => {
  it('서버와 같은 규칙으로 막는다(빈 칸·거꾸로·60일 초과)', () => {
    expect(periodError({ start: '2027-03-01', end: '2027-03-04' })).toBeNull()
    expect(periodError({ start: '2027-03-01', end: '2027-03-01' })).toBeNull()
    expect(periodError({ start: '', end: '2027-03-04' })).toMatch('골라')
    expect(periodError({ start: '2027-03-04', end: '2027-03-01' })).toMatch('빨라요')
    expect(periodError({ start: '2027-03-01', end: '2027-05-01' })).toMatch('60일')
  })

  it('예약 목록 조회 검색어', () => {
    expect(periodQuery({ start: '2027-03-01', end: '2027-03-04' })).toBe('?start=2027-03-01&end=2027-03-04')
    expect(periodQuery(null)).toBe('')
  })
})
