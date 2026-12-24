import { describe, expect, it } from 'vitest'
import { itemKind } from './labels'

describe('일정 종류', () => {
  it('약속은 이름으로 식당·카페를 구분한다', () => {
    expect(itemKind('appointment', '동문 흑돼지집').category).toBe('식당')
    expect(itemKind('appointment', '맛집').category).toBe('식당')
    expect(itemKind('appointment', '카페').category).toBe('카페')
    expect(itemKind('appointment', '친구와 약속').category).toBe('약속')
  })
  it('이름으로 모르면 넣을 때 고른 종류로 보인다', () => {
    expect(itemKind('appointment', '우진해장국', 'food').category).toBe('식당')
    expect(itemKind('appointment', '동문', 'shopping').category).toBe('쇼핑')
    expect(itemKind('appointment', '실내 전시관', 'nature').category).toBe('관람') // 날씨 때문에 장소를 바꾼 일정은 새 이름을 따른다
  })
  it('예약 종류는 그대로', () => {
    expect(itemKind('hotel', '흑돼지 호텔').category).toBe('숙소') // 숙소 이름의 낱말로 바꾸지 않는다
    expect(itemKind('hotel', '숙소', 'food').category).toBe('숙소')
    expect(itemKind('flight').category).toBe('항공')
  })
})
