import type { roadPaths } from '../../services/api'
import type { Pin } from './DayMap'

type Group = { offset: number; points: [number, number][] }

/** 원래 일정 번호가 끊긴 곳은 도로 요청도 나눈다. 화면에서만 찾은 좌표는 입력에 없다. */
export function roadGroups(pins: Pick<Pin, 'n' | 'lat' | 'lng'>[]) {
  const groups: Group[] = []
  pins.forEach((pin, i) => {
    if (!i || pin.n !== pins[i - 1].n + 1) groups.push({ offset: i, points: [] })
    groups[groups.length - 1].points.push([pin.lat, pin.lng])
  })
  return groups.filter(group => group.points.length > 1)
}

/** 한 구간의 조회가 실패해도 다른 구간의 경로와 이동 시간 인덱스는 유지한다. */
export async function continuousRoads(groups: Group[], fetchPaths: typeof roadPaths) {
  type Roads = Awaited<ReturnType<typeof roadPaths>>
  const paths: Roads['paths'] = []
  const legs: NonNullable<Roads['legs']> = []
  await Promise.all(groups.map(async ({ offset, points }) => {
    const result = await fetchPaths(points).catch(() => null)
    for (let i = 0; i < points.length - 1; i++) {
      paths[offset + i] = result?.paths[i] ?? null
      legs[offset + i] = result?.legs?.[i] ?? null
    }
  }))
  return { paths, legs }
}
