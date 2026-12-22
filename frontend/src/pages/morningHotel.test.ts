import { expect, it } from 'vitest'
import type { TimelineDay } from '../components/itinerary/Timeline'
import type { Item } from '../types/records'
import { morningHotel } from './ItineraryPage'

const tz = 'Asia/Seoul'
const item = (id: string, type: string, more: Partial<Item> = {}) => ({ id, type, status: 'booked', ...more }) as Item
const hotel = item('HTL-1', 'hotel', { checkin_until: '2027-05-24T23:00:00+09:00' })
const items = [item('FLT-1', 'flight'), item('CAR-1', 'rental'), item('APT-1', 'appointment'), hotel]
const day = (key: string, ...rows: string[]) =>
  ({ key, rows: rows.map((k) => ({ key: k, muted: k.endsWith('-old') })) }) as unknown as TimelineDay
const from = (d: TimelineDay, list = items) => morningHotel(list, d, tz)?.id

it('체크인한 다음 날은 그 숙소에서 나선다', () => {
  expect(from(day('2027-05-25', 'APT-1'))).toBe('HTL-1')
  expect(from(day('2027-05-25', 'CAR-1-old', 'APT-1'))).toBe('HTL-1')
})

it('묵었는지 분명하지 않으면 넣지 않는다', () => {
  expect(from(day('2027-05-24', 'FLT-1', 'APT-1', 'HTL-1'))).toBeUndefined() // 도착한 날
  expect(from(day('2027-05-26', 'APT-1'))).toBeUndefined() // 이틀 뒤: 더 묵는지 모른다
  expect(from(day('2027-05-25', 'FLT-1', 'APT-1'))).toBeUndefined() // 다음 날에야 비행기로 도착
  expect(from(day('2027-05-25', 'move', 'HTL-1'))).toBeUndefined() // 자정을 넘겨 숙소에 도착
  expect(from(day('2027-05-25', 'APT-1', 'HTL-1'))).toBeUndefined()
  expect(from(day('2027-05-25', 'APT-1'), [...items.slice(0, 3), { ...hotel, status: 'cancelled' } as Item])).toBeUndefined()
})
