import { describe, expect, it } from 'vitest'
import { itemKind } from './labels'

describe('일정 종류', () => {
  it('약속은 이름으로 식당·카페를 구분한다', () => {
    expect(itemKind('appointment', '동문 흑돼지집').category).toBe('식당')
    expect(itemKind('appointment', '맛집').category).toBe('식당')
    expect(itemKind('appointment', '카페').category).toBe('카페')
    expect(itemKind('appointment', '친구와 약속').category).toBe('약속')
  })
  it('예약 종류는 그대로', () => {
    expect(itemKind('hotel', '흑돼지 호텔').category).toBe('숙소') // 숙소 이름의 낱말로 바꾸지 않는다
    expect(itemKind('flight').category).toBe('항공')
  })
})
