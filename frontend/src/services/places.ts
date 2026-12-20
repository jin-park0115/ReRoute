import type { Item } from '../types/records'

// 공항 코드는 확인된 지점만 쓴다. 다른 장소는 검색 결과 또는 사용자가 확인한 좌표를 검증한다.
export const AIRPORTS: Record<string, [number, number]> = {
  GMP: [37.5583, 126.7906],
  ICN: [37.4602, 126.4407],
  CJU: [33.5104, 126.4914], // 제주국제공항
}

export function placePoint(item?: Item): [number, number] | undefined {
  if (!item || item.status === 'cancelled' || !item.place_coords) return
  const { latitude, longitude } = item.place_coords
  return checkedPoint(latitude, longitude)
}

export function checkedPoint(latitude: number, longitude: number): [number, number] | undefined {
  if (Number.isFinite(latitude) && Number.isFinite(longitude) && Math.abs(latitude) <= 85
    && Math.abs(longitude) <= 180 && (latitude || longitude)) return [latitude, longitude]
}
