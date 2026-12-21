import { describe, expect, it, vi } from 'vitest'
import { continuousRoads, roadGroups } from './continuousRoads'

const pin = (n: number) => ({ n, lat: 33, lng: 126 + n / 100 })

describe('일정의 연속된 도로 구간', () => {
  it('가운데가 임시 핀이거나 미확인이면 양 끝을 잇지 않는다', async () => {
    const fetchPaths = vi.fn()
    const result = await continuousRoads(roadGroups([pin(1), pin(3)]), fetchPaths)
    expect(fetchPaths).not.toHaveBeenCalled()
    expect(result.paths).toEqual([])
  })

  it('빠진 구간 앞뒤는 따로 조회하고 성공한 구간의 시간과 선만 원래 위치에 둔다', async () => {
    const groups = roadGroups([1, 2, 4, 5].map(pin))
    const fetchPaths = vi.fn().mockRejectedValueOnce(new Error())
      .mockResolvedValueOnce({ paths: [groups[1].points], legs: [{ minutes: 7 }] })
    const result = await continuousRoads(groups, fetchPaths)
    expect(fetchPaths.mock.calls).toEqual([[[[33, 126.01], [33, 126.02]]], [[[33, 126.04], [33, 126.05]]]])
    expect(result.paths[0]).toBeNull()
    expect(result.paths[1]).toBeFalsy()
    expect(result.paths[2]).toEqual(groups[1].points)
    expect(result.legs[2]?.minutes).toBe(7)
  })
})
