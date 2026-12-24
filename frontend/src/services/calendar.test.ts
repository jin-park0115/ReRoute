import { expect, it } from 'vitest'
import { addDays, addMonths, dateLabel, monthOf, nights } from './calendar'

it('월말과 윤년, 해가 바뀌는 날을 센다', () => {
  expect(addDays('2026-12-31', 1)).toBe('2027-01-01')
  expect(addDays('2028-03-01', -1)).toBe('2028-02-29')
  expect(addMonths('2027-01-31', 1)).toBe('2027-02-28')
  expect(addMonths('2028-01-31', 1)).toBe('2028-02-29')
  expect(addMonths('2026-12-15', 1)).toBe('2027-01-15')
  expect(addMonths('2027-01-15', -1)).toBe('2026-12-15')
})

it('달의 첫 요일과 날짜 수가 맞다', () => {
  const january = monthOf('2027-01-15')
  expect(january.blank).toBe(5) // 2027년 1월 1일은 금요일
  expect([january.days.length, january.days[0], january.days.at(-1)]).toEqual([31, '2027-01-01', '2027-01-31'])
  expect(monthOf('2028-02-10').days).toHaveLength(29)
  expect(monthOf('2027-02-10').days).toHaveLength(28)
})

it('날짜와 기간을 말로 쓴다', () => {
  expect(dateLabel('2027-01-15')).toBe('1월 15일 (금)')
  expect(nights('2027-01-15', '2027-01-17')).toBe('2박 3일')
  expect(nights('2026-12-30', '2027-01-02')).toBe('3박 4일')
  expect(nights('2027-01-15', '2027-01-15')).toBe('당일')
})
