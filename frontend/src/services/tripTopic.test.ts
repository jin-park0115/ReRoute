import { describe, expect, it } from 'vitest'
import { otherTopic } from './tripTopic'

describe('루티가 대화를 저장하기 전 여행 확인', () => {
  const jeju = '제주 여행 · 2027.05.24'
  it('다른 목적지와 기존에 이름을 붙인 여행을 알아본다', () => {
    expect(otherTopic('일본 여행 예산은 얼마야?', jeju, [])).toBe('일본 여행')
    expect(otherTopic('졸업기념 일정 바꿔줘', jeju, ['졸업기념 · 2027.06.03'])).toBe('졸업기념 여행')
    expect(otherTopic('새 여행을 계획할래', jeju, [])).toBe('새 여행')
  })
  it('비교는 확인만 하고 현재 여행에 관한 말은 계속 이어간다', () => {
    expect(otherTopic('제주보다 일본이 좋아', jeju, [])).toBe('일본 여행')
    expect(otherTopic('제주 여행 내일 일정', jeju, [jeju])).toBe('')
    expect(otherTopic('이번 여행 예산은?', jeju, [])).toBe('')
  })
})
