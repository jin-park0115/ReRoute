import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { checkTaxi } from '../../services/api'
import type { ServerTrip, TaxiEstimate } from '../../types/records'
import { AirportTaxi, pointFrom } from './AirportTaxi'

const trip: ServerTrip = {
  mode: 'cached', steps: [], preferences_log: [], chat: [], schedule_log: [], vendor_requests: [], proposals: [], notified: [],
  trip_id: 'T', scenario_id: 'custom', tz: 'Asia/Seoul', taxi_airports: { f: 'CJU' },
  items: [
    { id: 'f', type: 'flight', flight: 'RR901', status: 'booked' },
    { id: 'h', type: 'hotel', name: '제주 숙소', status: 'booked', revision: 1 },
    { id: 'd', type: 'appointment', name: '취소한 약속', status: 'cancelled' },
  ],
}
const receipt: TaxiEstimate = {
  airport: 'CJU', source: 'kakao_mobility', flight_id: 'f', destination_id: 'h', destination_revision: 1,
  checked_at: '2027-05-24T20:31:00+09:00', depart: '2027-05-24T23:50:00+09:00',
  arrive: '2027-05-25T00:21:00+09:00', minutes: 31, taxi: 9000, toll: 1000, cost: 10000,
}
const render = (value: ServerTrip) => renderToStaticMarkup(<AirportTaxi trip={value} sync={() => true} />)

afterEach(() => vi.unstubAllGlobals())

it('실제 예약에서 확인한 공항만 보이고 시연에는 조회가 없다', () => {
  expect(render({ ...trip, scenario_id: 'S1' })).toBe('')
  expect(render({ ...trip, taxi_airports: undefined })).toBe('')
  const html = render(trip)
  expect(html).toContain('제주공항')
  expect(html).not.toContain('취소한 약속')
  expect(html).not.toContain('42,000')
  expect(html).toContain('disabled')
})

it('같은 이름의 숙소는 날짜와 마감 시각으로 구분한다', () => {
  const hotel = trip.items[1]
  const html = render({ ...trip, items: [
    trip.items[0], { ...hotel, checkin_until: '2027-05-24T22:00:00+09:00' },
    { ...hotel, id: 'h2', checkin_until: '2027-05-25T22:00:00+09:00' },
  ] })
  expect(html).toContain('05-24 22:00')
  expect(html).toContain('05-25 22:00')
})

it('좌표를 모르면 조회하지 않는다', () => {
  for (const text of ['', '126.53,33.5', '애월', '0,0', '33.5,126.53,1']) expect(pointFrom(text)).toBeUndefined()
  expect(pointFrom('33.5, 126.53')).toEqual({ latitude: 33.5, longitude: 126.53 })
})

it('재진입 시 승인 당시의 출처, 조회 시각, 통행료와 날짜를 구분한다', () => {
  const html = render({ ...trip, airport_taxi: receipt })
  for (const text of ['승인 당시', '카카오모빌리티', '20:31', '택시비 9,000원', '통행료 1,000원', '내일 00:21']) {
    expect(html).toContain(text)
  }
})

it('승인 후 결항이나 지연이 오면 예전 금액과 도착 시각 대신 재조회 안내를 표시한다', () => {
  const notice = '결항 안내가 있어요. 새 항공편을 확인한 뒤 택시 견적을 다시 조회해 주세요.'
  const html = render({ ...trip, airport_taxi: receipt, airport_taxi_notice: notice, taxi_airports: {} })
  expect(html).toContain(notice)
  expect(html).not.toContain('10,000원')
  expect(html).not.toContain('00:21')
})

it('공항 출발 예측과 조회 당시 교통을 구분한다', () => {
  const html = render({ ...trip, airport_taxi: { ...receipt, traffic_basis: 'forecast' } })
  expect(html).toContain('공항 출발 예정 시각의 교통 예측')
  expect(html).not.toContain('조회 당시 교통 기준')
  expect(render({ ...trip, airport_taxi: receipt })).toContain('조회 당시 교통 기준')
})

it('이전 견적을 변경된 목적지의 요금으로 표시하지 않는다', () => {
  const changed = { ...trip, items: trip.items.map(i => ({ ...i, revision: 2 })), airport_taxi: receipt }
  expect(render(changed)).toContain('목적지 재확인 필요')
  expect(render(changed)).not.toContain('제주공항 → 제주 숙소')
})

it('조건이 바뀐 409 응답을 새 견적으로 돌려주고 승인 요청에는 서버 ID만 담는다', async () => {
  const next = { status: 'pending', quote_id: 'new', estimate: receipt, trip }
  const mock = vi.fn().mockResolvedValue(new Response(JSON.stringify(next), { status: 409 }))
  vi.stubGlobal('fetch', mock)
  expect(await checkTaxi({ quote_id: 'old' })).toEqual(next)
  expect(JSON.parse(mock.mock.calls[0][1].body)).toEqual({ quote_id: 'old' })
})
