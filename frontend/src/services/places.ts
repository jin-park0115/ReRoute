import type { Item } from '../types/records'

// 공항 코드가 일치하거나 실제 장소 검색 결과가 있는 지점만 표시한다.
export const AIRPORTS: Record<string, [number, number]> = {
  GMP: [37.5583, 126.7906],
  ICN: [37.4478, 126.4515], // 1터미널 앞
  CJU: [33.5104, 126.4914], // 제주국제공항
}

export function placePoint(item?: Item): [number, number] | undefined {
  if (!item || item.status === 'cancelled' || !item.place_coords) return
  const { latitude, longitude } = item.place_coords
  if (Number.isFinite(latitude) && Number.isFinite(longitude) && Math.abs(latitude) <= 85
    && Math.abs(longitude) <= 180 && (latitude || longitude)) return [latitude, longitude]
}
