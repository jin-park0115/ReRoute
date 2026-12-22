import { AIRPORTS, placePoint } from '../../services/places'
import { altName, dayKey, hhmm, won, type Trip, type TripView } from '../../services/tripView'
import type { Item } from '../../types/records'
import { airport } from '../common/labels'
import type { Pin } from './DayMap'
import type { TimelineDay } from './Timeline'

type Point = [number, number]
type Stop = Pick<Pin, 'key' | 'label' | 'n'> & { point?: Point }
export interface GroundRoute {
  display: 'map' | 'missing' | 'overlap'
  id: string
  approved: boolean
  origin: Stop
  pickup?: Stop
  destination: Stop
  transport: string
  detail: string
  budget: string
}

// 목록의 날짜와 번호를 그대로 쓴다. 다음 날로 밀린 픽업은 원래 날짜의 취소선 행에 연결한다.
export function groundRoute(v: TripView, day: TimelineDay, trip: Trip): GroundRoute | undefined {
  const proposal = v.offer?.proposal
  const ride = v.ride
  const choice = v.chosen
  const approved = proposal?.status === 'approved' || (!v.offer && !!ride)
  if (!approved && proposal?.status !== 'pending_approval') return
  if (v.offer && (!choice?.pass || choice.kind === 'flight' || choice.id !== proposal?.alternative_id)) return
  const saved = approved && ride && (!v.offer || (ride.proposal_id === proposal?.proposal_id
    && ride.alternative_id === proposal.alternative_id)) ? ride : undefined
  const travel = saved ?? choice
  const id = proposal?.proposal_id ?? saved?.proposal_id
  if (!id || !travel || dayKey(travel.arrive, v.tz) !== day.key) return

  // 복원한 승인 기록은 대상 ID를 우선한다. 여러 편·숙소 중 어느 것인지 모르면 그리지 않는다.
  const active = (type: string) => v.items.filter(i => i.type === type && i.status !== 'cancelled')
  const flights = active('flight')
  const candidates = flights.filter(i => saved ? i.id === saved.flight_id : flights.length === 1 || !!v.impact?.new_times[i.id])
  const hotels = active('hotel').filter(i => !saved || i.id === saved.hotel_id)
  if (candidates.length !== 1 || candidates[0].id !== v.flight?.id || hotels.length !== 1) return
  const flight = candidates[0]
  const hotel = hotels[0]
  const stop = (item: Item, label: string, point?: Point): Stop | undefined => {
    const n = day.rows.findIndex(r => r.key === item.id || r.key === item.id + '-old')
    if (n < 0) return
    return { key: day.rows[n].key, n: n + 1, label, point }
  }
  const origin = stop(flight, airport(flight.location) + '공항', AIRPORTS[flight.location ?? ''])
  const destination = stop(hotel, hotel.name || '숙소', placePoint(hotel))
  if (!origin || !destination) return
  const cars = active('rental').filter(i => v.openRisks.includes(i.id) && i.pickup_at &&
    dayKey(i.pickup_at, v.tz) === day.key)
  if (!approved && cars.length > 1) return
  const car = !approved && cars[0]
  const pickup = car ? stop(car, car.name || '렌터카', placePoint(car)) : undefined
  // 모든 지점이 확인되고 겹치지 않을 때만 비교 경로선을 그린다.
  const points = pickup ? [origin.point, pickup.point, destination.point] : [origin.point, destination.point]
  const display = points.some(p => !p) ? 'missing'
    : new Set(points.map(p => p?.join(','))).size < points.length ? 'overlap' : 'map'
  const transport = 'alternative_id' in travel
    ? travel.name ?? trip.alternatives.find(a => a.id === travel.alternative_id)?.name ?? '승인한 이동편'
    : altName(trip, travel)
  return {
    id, approved, origin, destination, pickup, transport, display,
    budget: v.budget != null ? `추가 예산 ${won(v.budget)}` : '',
    detail: `${hhmm(travel.arrive, v.tz)} 도착 예상 · ${travel.cost === null ? '요금 미확인' : won(travel.cost)}`,
  }
}
