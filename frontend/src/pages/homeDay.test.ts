import { describe, expect, it } from 'vitest'
import type { Item } from '../types/records'
import { homeDay } from './HomePage'

const items = [
  { id: 'H', type: 'hotel', checkin_until: '2027-05-25T22:00:00+09:00' },
  { id: 'A', type: 'appointment', at: '2027-05-24T19:00:00+09:00' },
] as Item[]
const tz = 'Asia/Seoul'

describe('홈의 하루', () => {
  it('여행 전에는 첫날을 다가오는 일정으로', () => {
    expect(homeDay(items, '2027-05-01T10:00:00+09:00', tz)).toMatchObject({ upcoming: true, day: '2027-05-24' })
  })
  it('여행 중·후에는 오늘', () => {
    expect(homeDay(items, '2027-05-25T08:00:00+09:00', tz)).toMatchObject({ upcoming: false, day: '2027-05-25' })
    expect(homeDay(items, '2027-06-01T08:00:00+09:00', tz)).toMatchObject({ upcoming: false, day: '2027-06-01' })
  })
})
