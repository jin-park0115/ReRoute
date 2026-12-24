import { afterEach, describe, expect, it, vi } from 'vitest'
import { clearPeriod, loadPeriod, periodError, periodQuery, pickPeriod, savePeriod } from './tripPeriod'

afterEach(() => vi.unstubAllGlobals())

describe('여행 기간', () => {
  it('서버와 같은 규칙으로 막는다(빈 칸·거꾸로·60일 초과)', () => {
    expect(periodError({ start: '2027-03-01', end: '2027-03-04' })).toBeNull()
    expect(periodError({ start: '2027-03-01', end: '2027-03-01' })).toBeNull()
    expect(periodError({ start: '', end: '2027-03-04' })).toMatch('골라')
    expect(periodError({ start: '2027-03-04', end: '2027-03-01' })).toMatch('빨라요')
    expect(periodError({ start: '2027-03-01', end: '2027-05-01' })).toMatch('60일')
  })

  it('아직 안 정했어요: 지난 여행의 기간으로 예약을 찾지 않는다', () => {
    const memory = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (k: string) => memory.get(k) ?? null, setItem: (k: string, v: string) => memory.set(k, v), removeItem: (k: string) => memory.delete(k),
    })
    savePeriod({ start: '2027-01-15', end: '2027-01-17' })
    expect(periodQuery()).toContain('2027-01-15')
    clearPeriod()
    expect(loadPeriod()).toBeNull()
    expect(periodQuery()).toBe('')
  })

  it('달력에서 가는 날과 오는 날을 이어서 고른다', () => {
    const start = pickPeriod({ start: '', end: '' }, '2027-01-15')
    expect(start).toEqual({ start: '2027-01-15', end: '' })
    expect(pickPeriod(start, '2027-01-17')).toEqual({ start: '2027-01-15', end: '2027-01-17' })
    expect(pickPeriod(start, '2027-01-15')).toEqual({ start: '2027-01-15', end: '2027-01-15' }) // 당일
    expect(pickPeriod(start, '2027-01-10')).toEqual({ start: '2027-01-10', end: '' }) // 앞을 누르면 가는 날을 바꾼다
    expect(pickPeriod({ start: '2027-01-15', end: '2027-01-17' }, '2027-01-20')).toEqual({ start: '2027-01-20', end: '' })
  })

  it('예약 목록 조회 검색어', () => {
    expect(periodQuery({ start: '2027-03-01', end: '2027-03-04' })).toBe('?start=2027-03-01&end=2027-03-04')
    expect(periodQuery(null)).toBe('')
  })
})
