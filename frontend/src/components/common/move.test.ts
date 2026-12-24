import { expect, it } from 'vitest'
import { moveKind } from './move'

it('탭끼리는 누른 탭 쪽으로, 안쪽 화면은 들어갔다가 되돌아 나온다', () => {
  expect(moveKind('home', 'itinerary')).toBe('next')
  expect(moveKind('itinerary', 'chat')).toBe('prev')
  expect(moveKind('chat', 'bookings')).toBe('push')
  expect(moveKind('connect', 'bookings')).toBe('push')
  expect(moveKind('bookings', 'chat')).toBe('pop')
  expect(moveKind('chat', 'chat')).toBeNull()
})
