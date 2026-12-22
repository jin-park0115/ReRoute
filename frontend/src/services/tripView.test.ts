// 실제 기록(public/records)으로 화면 데이터 변환을 확인한다. 기록을 다시 만들면(export_demo.py) 이 테스트로 깨짐을 잡는다.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { AlternativesPage } from '../pages/AlternativesPage'
import { HomePage } from '../pages/HomePage'
import { ItineraryPage, selectDay } from '../pages/ItineraryPage'
import { DayMap } from '../components/itinerary/DayMap'
import { TimeGrid } from '../components/itinerary/TimeGrid'
import { MapPin } from 'lucide-react'
import type { Replay } from '../hooks/useReplay'
import { WeatherNotice } from '../components/common/WeatherNotice'
import { describe, expect, it } from 'vitest'
import type { Alternative, RecordIndex, Run, StateRecord } from '../types/records'
import { heroScene } from '../components/common/labels'
import { parseLog } from './records'
import { altArrival, altCost, altName, budgetVariants, deriveView, minutesBetween, optionVariants, sameOptions, userActions } from './tripView'

const DIR = fileURLToPath(new URL('../../public/records', import.meta.url))
const read = (f: string) => readFileSync(join(DIR, f), 'utf-8')
const index = JSON.parse(read('index.json')) as RecordIndex
const runs: Record<string, Run> = Object.fromEntries(index.scenarios.map((e) => [e.id, {
  entry: e, record: JSON.parse(read(e.state)) as StateRecord, log: parseLog(read(e.log)),
}]))
const view = (id: string, pos: number) => deriveView(runs[id], pos, index.trip)

it('전체 시간표에서도 업체 확인 대기와 장소 변경이 구별된다', () => {
  const rows = ['업체 확인 대기', '장소 변경'].map((text, i) => ({
    key: String(i), at: '2027-05-25T10:30:00+09:00', icon: MapPin, title: '일정', category: '약속',
    badge: { text, tone: 'neutral' as const },
  }))
  const html = renderToStaticMarkup(createElement(TimeGrid, { tz: 'Asia/Seoul', open: () => {},
    days: [{ key: '2027-05-25', date: '5.25', label: '', rows }] }))
  expect(html).toContain('업체 확인 대기')
  expect(html).toContain('장소 변경')
  expect(html).not.toContain('업체 확인 완료')
})

function itinerary(state: ReturnType<typeof view>, now: string) {
  const replay = { view: state, weather: { linked: true, data: { now } } } as Replay
  return renderToStaticMarkup(createElement(ItineraryPage, { r: replay, trip: index.trip, demo: false, go: () => {}, toast: () => {} }))
}

describe('내 일정의 공항 이동 경로 비교', () => {
  const draw = (state: ReturnType<typeof view>) => itinerary(state, '2027-05-24T11:30:00Z')
  const located = (pos = 1) => {
    const state = structuredClone(view('S1', pos))
    state.items.find(i => i.type === 'rental')!.place_coords = { latitude: 33.498, longitude: 126.522 }
    state.items.find(i => i.type === 'hotel')!.place_coords = { latitude: 33.4822, longitude: 126.467 }
    return state
  }
  // 지도가 이어 그리는 핀 순서(기존 경유 original, 추천 suggested)
  const line = (html: string, kind: 'original' | 'suggested') => html.match(new RegExp(`data-${kind}="([^"]+)"`))?.[1].split(' ')

  it('기존 경유와 추천 이동을 함께 그리며, 도착이 늦어져도 공항이 1번이고 공항부터 출발한다', () => {
    const state = located()
    const before = structuredClone(state)
    const html = draw(state)
    const via = line(html, 'original')!
    expect(via).toHaveLength(3)
    expect(html).toContain('data-view=')
    expect(html).toContain('목록 올리기')
    expect(html).not.toContain('위치를 찾지 못해')
    expect(line(html, 'suggested')).toEqual([via[0], via[2]])
    expect(html).toContain('2번 바른렌터카 제주공항점 일정 보기')
    expect(html).toContain('21:40 도착 예상 · 42,000원')
    expect(html).not.toContain('id="row-move"')
    expect(state).toEqual(before)
  })

  it('실제 장소 위치가 없거나 겹치면 지도 위에 추정 경로를 만들지 않는다', () => {
    const raw = draw(view('S1', 1))
    expect(raw).toContain('위치를 찾지 못해 지도에 없어요')
    expect(raw).toContain('id="row-CAR-1-old"')
    expect(raw).toContain('data-view="33.510400,126.491400')
    expect(raw).toContain('목록 올리기')
    expect(raw).not.toContain('장소 순서만')
    expect(raw).not.toContain('data-original')
    expect(raw).toContain('이동 방법 선택')
    expect(raw).not.toContain('좌표를 입력')
    expect(raw).not.toContain('data-suggested')
    const state = located()
    const hotel = state.items.find(i => i.type === 'hotel')!
    hotel.place_coords = state.items.find(i => i.type === 'rental')!.place_coords
    expect(draw(state)).toContain('가까운 장소가 겹쳐 있어요')
    expect(draw(state)).toContain('data-view=')
    expect(draw(state)).not.toContain('data-original')
    expect(draw(state)).not.toContain('data-suggested')
    hotel.place_coords = { latitude: 89, longitude: 0 }
    expect(draw(state)).toContain('위치를 찾지 못해 지도에 없어요')
    expect(draw(state)).toContain('data-view=')
    expect(draw(state)).not.toContain('data-suggested')
    expect(draw(state)).not.toContain('번 해솔 스테이 일정 보기')
  })

  it('리무진 추천에서 숙소·픽업지 좌표가 없어도 확인된 제주공항을 지도에 표시한다', () => {
    const html = draw(view('S11', 1))
    expect(html).toContain('리무진 버스')
    expect(html).toContain('22:10 도착 예상 · 5,500원')
    expect(html).toContain('바른렌터카 제주공항점, 해솔 스테이')
    expect(html).toContain('data-view="33.510400,126.491400')
    expect(html).not.toContain('장소 순서만')
    expect(html).not.toContain('data-original')
    expect(html).not.toContain('data-suggested')
  })

  it('좌표가 하나도 없으면 지도나 그림 없이 이동 정보와 일정 목록만 보여 준다', () => {
    const state = structuredClone(view('S1', 1))
    state.items.find(i => i.type === 'flight')!.location = 'XXX'
    const html = draw(state)
    expect(html).toContain('장소 위치를 찾지 못해 목록만 보여 드려요.')
    expect(html).not.toContain('장소 순서만')
    expect(html).not.toContain('data-view=')
    expect(html).not.toContain('목록 올리기')
    expect(html).toContain('이동 방법 선택')
  })

  it('승인 후에는 숙소까지 반영된 경로만 그린다', () => {
    for (const pos of [2, 3]) {
      const html = draw(located(pos))
      expect(html).toContain('바꾼 경로')
      expect(line(html, 'suggested')).toHaveLength(2)
      expect(line(html, 'original')).toBeUndefined()
      expect(html).toContain('id="row-move"')
    }
  })

  it('제안 전·거절·정정·만료·대체 항공편에는 지상 추천 경로가 없다', () => {
    const expired = located()
    expired.offer!.proposal!.status = 'expired'
    for (const state of [view('S1', 0), view('S5', 2), view('S4', 2), expired, view('S8', 1)]) {
      const html = draw(state)
      expect(html).not.toContain('공항에서 숙소까지 이동 경로')
      expect(line(html, 'suggested')).toBeUndefined()
    }
  })

  it('다른 날짜, 취소한 숙소, 목적지가 모호한 이동을 섞지 않는다', () => {
    const later = located()
    later.chosen!.arrive = '2027-05-25T00:15:00+09:00'
    const cancelled = located()
    cancelled.items.find(i => i.type === 'hotel')!.status = 'cancelled'
    const multiple = located()
    multiple.items.push({ ...multiple.items.find(i => i.type === 'hotel')!, id: 'another' })
    for (const state of [later, cancelled, multiple]) {
      expect(draw(state)).not.toContain('공항에서 숙소까지 이동 경로')
    }
  })
})

it('23:30 도착이 다음 날 00:30으로 밀리면 그날로 옮기고, 도착 전인 00:15 약속은 그 뒤에 놓인다', () => {
  const state = view('S1', 0)
  const flight = { ...state.flight!, arrive: '2027-05-24T23:30:00+09:00' }
  state.items = [flight, { ...flight, type: 'appointment', id: 'early', at: '2027-05-25T00:15:00+09:00' }]
  state.arrivals = { [flight.id]: '2027-05-25T00:30:00+09:00' }
  const html = itinerary(state, '2027-05-24T16:00:00Z')
  expect(html).not.toContain('value="2027-05-24"')
  expect(html).toMatch(/5\.25 화.{0,40}오늘/)
  expect(html).toContain(`id="row-${flight.id}"`)
  expect(html.indexOf('id="row-early"')).toBeGreaterThan(html.indexOf(`id="row-${flight.id}"`))
  expect(html).toContain('23:30</s> 00:30')
  expect(itinerary(state, '2027-05-24T14:59:00Z')).toMatch(/5\.25 화.{0,40}내일/)
  expect(itinerary(state, '2027-05-01T00:00:00Z')).not.toMatch(/오늘|내일/)
})

it('승인된 KE9002의 두 공항을 모두 포함하고 미등록 출발 공항은 핀을 생략한다', () => {
  const state = structuredClone(view('S8', 2))
  state.items = [state.flight!]
  const html = itinerary(state, state.arrival!)
  expect(html).toContain('1번 KE9002 출발 일정 보기')
  expect(html).toContain('2번 KE9002')
  expect(html).toContain('126.641000')
  state.chosen!.booking_card!.origin = 'XXX'
  const unknown = itinerary(state, state.arrival!)
  expect(unknown).not.toContain('1번 KE9002 출발 일정 보기')
  expect(unknown).toContain('33.510400,126.491400')
})

it('시간표 번호를 누르면 그 핀을 가운데에 가까이 보이고 전체 보기로 돌아간다', () => {
  const pins = [
    { n: 1, key: 'FLT-1', label: '공항', lat: 33.5104, lng: 126.4914 },
    { n: 3, key: 'HTL-1', label: '숙소', lat: 33.25, lng: 126.56 },
  ]
  const all = renderToStaticMarkup(createElement(DayMap, { pins, title: '지도' }))
  const near = renderToStaticMarkup(createElement(DayMap, { pins, title: '지도', focus: 'HTL-1', onClearFocus: () => {} }))
  expect(all).not.toContain('전체 보기')
  expect(near).toContain('data-view="33.250000,126.560000,15"')
  expect(near).toContain('전체 보기')
})

it('핀 없는 지도는 여행지 중심을 쓰고 좌표도 없으면 지도 없이 안내한다', () => {
  const props = { pins: [], title: '인천 일정 지도' }
  for (const height of [200, 260, 640]) {
    const html = renderToStaticMarkup(createElement(DayMap, { ...props, height, center: [37.4602, 126.4407] }))
    expect(html).toContain('37.460200,126.440700')
    expect(html).not.toContain('지도 데이터 © Google')
  }
  const empty = renderToStaticMarkup(createElement(DayMap, props))
  expect(empty).toContain('지도에 표시할 장소가 없어요')
  expect(empty).not.toContain('data-view=')
})

it('선택일 앞에 날짜가 추가돼도 선택을 유지하고 마지막 날이 사라지면 남은 날짜를 고른다', () => {
  const days = ['2027-05-24', '2027-05-25'].map((key) => ({ key, date: key, rows: [], label: '' }))
  expect(selectDay(days, days[1].key)).toBe(days[1])
  expect(selectDay(days.slice(0, 1), days[1].key)).toBe(days[0])
  expect(selectDay([], days[1].key)).toBeUndefined()
})

it('S25 야외 일정 예보와 대안을 지각 위험이나 교통 제안과 구분한다', () => {
  expect(view('S25', 0).weather).toEqual([])
  const v = view('S25', 1)
  expect(v.weather).toMatchObject([{ peak_pct: 70, suggested_pct: 30, suggested_start: '2027-05-25T12:00:00+09:00' }])
  expect(v.openRisks).toEqual([])
  expect(v.offer).toBeNull()
  expect(v.sources['WX-JEJU-0525-09'].label).toBe('시간별 강수 확률')
  const html = renderToStaticMarkup(createElement(WeatherNotice, { advice: v.weather![0], tz: v.tz }))
  for (const part of ['애월 해안 산책', '70%', '12:00', '30%', '제주 박물관 입장권', '기존 일정은 그대로']) {
    expect(html).toContain(part)
  }
})

it('중복 예보는 무시하고 정정 예보나 일정 변경 뒤에는 옛 추천을 숨긴다', () => {
  const run = structuredClone(runs.S25)
  const step = run.record.steps[0]
  const next = structuredClone(step)
  next.shown = { impact: null, drafts: [], alternatives: [] }
  run.record.steps.push(next)
  expect(deriveView(run, 2, index.trip).weather).toHaveLength(1)
  next.shown.weather_area = '제주 애월'
  expect(deriveView(run, 2, index.trip).weather).toEqual([])
  step.items.find((i) => i.id === 'APT-1')!.at = '2027-05-25T12:00:00+09:00'
  expect(deriveView(run, 1, index.trip).weather).toEqual([])
})

it('항공편은 공항과 숙소 도착 시각을 구분하고 변경 비용의 범위를 표시한다', () => {
  const flight: Alternative = {
    id: 'ALT-FLIGHT-KE9002', kind: 'flight', flight: 'KE9002', pass: true, reason: '', transfers: 0,
    airport_arrive: '2027-05-24T19:05:00+09:00', arrive: '2027-05-24T20:15:00+09:00', cost: 50000,
  }
  expect(altName(index.trip, flight)).toBe('KE9002')
  expect(altArrival(flight, 'Asia/Seoul')).toBe('19:05 공항 도착 · 택시 직행 시 20:15 숙소 도착')
  expect(altCost(flight)).toBe('항공편 변경 50,000원 · 도착 후 이동비 별도')
})

it('기존 지상 대안에는 항공편 안내가 붙지 않는다', () => {
  const taxi = view('S1', 1).chosen!
  expect(altName(index.trip, taxi)).toBe('택시')
  expect(altArrival(taxi, 'Asia/Seoul')).toBe('21:40 숙소 도착')
  expect(altCost(taxi)).toBe('42,000원')
})

describe('대체 항공편 재생', () => {
  it('S8 승인 후 직전 지연 안내 대신 새 편과 새 시각을 보여 준다', () => {
    const before = view('S8', 1)
    expect(before.flight?.flight).toBe('KE1207')
    expect(before.arrival).toContain('20:30')
    expect(before.chosen?.unconfirmed).toContain('TKT-1')
    expect(before.offer?.drafts.map((d) => d.kind)).toContain('flight_change_request')
    const after = view('S8', 2)
    expect(after.stage).toBe('approved')
    expect(after.flight?.flight).toBe('KE9002')
    expect(before.chosen?.booking_card).toMatchObject({
      flight: 'KE9002', passengers: 1, checked_bag: true, seat_preference: '창가', extra_cost: 50000,
      airport_arrive: '2027-05-24T19:05:00+09:00', demo: true,
    })
    expect(after.chosen?.booking_card).toEqual(before.chosen?.booking_card)
    expect(after.chosen?.depart).toContain('17:50')
    expect(after.arrival).toContain('19:05')
    expect(after.chosen?.arrive).toContain('20:15')
    expect(after.impact?.new_times.pickup_done).toContain('20:00')
    expect(after.openRisks).toEqual([])
    expect(after.vendor).toBeNull()
    expect(after.flight?.vendor_status).toBe('waiting')
  })

  it('S9 거절 후 기존 편과 택시만 반영하고 항공사 문의를 숨긴다', () => {
    const v = view('S9', 2)
    expect(v.stage).toBe('rejected')
    expect(v.flight?.flight).toBe('KE1207')
    expect(v.arrival).toContain('20:30')
    expect(v.chosen?.id).toBe('ALT-TAXI')
    expect(v.offer?.alternatives.some((a) => a.booking_card)).toBe(false)
    expect(v.offer?.alternatives.some((a) => a.kind === 'flight')).toBe(false)
    expect(v.offer?.drafts.some((d) => d.text.includes('KE9002'))).toBe(false)
    expect(v.offer?.drafts.some((d) => d.text.includes('택시'))).toBe(true)
  })

  it('서로 다른 필수 일정과 출발 공항 조건의 선택지를 섞지 않는다', () => {
    expect(userActions(runs, 'S8', 1).map((a) => a.event.type)).toEqual(['user_approved'])
    expect(userActions(runs, 'S9', 1).map((a) => a.event.type)).toEqual(['user_rejected'])
    expect(optionVariants(runs, 'S9').map((r) => r.entry.id)).not.toContain('S1')
  })
})

describe('S1 개입 → 승인 → 업체 회신', () => {
  it('시작 전에는 정상 일정', () => {
    expect(view('S1', 0).stage).toBe('normal')
  })
  it('개입: 위험 2건, 택시 추천, 초안 3건', () => {
    const v = view('S1', 1)
    expect(v.stage).toBe('intervene')
    expect(v.openRisks).toEqual(['CAR-1', 'APT-1'])
    expect(v.offer?.recommended).toBe('ALT-TAXI')
    expect(v.offer?.drafts.map((d) => d.kind)).toEqual(['schedule_diff', 'vendor_request', 'late_notice'])
    expect(minutesBetween(v.flight!.arrive!, v.arrival!)).toBe(150)
  })
  it('같은 첫 이벤트의 S5 거절(리무진)로 이어 갈 수 있다', () => {
    const acts = userActions(runs, 'S1', 1).map((a) => [a.runId, a.event.type, a.event.chosen_instead ?? null])
    expect(acts).toEqual([['S1', 'user_approved', null], ['S5', 'user_rejected', 'ALT-LIMO']])
  })
  it('승인 후 업체 확인 대기, 회신 후 해결', () => {
    expect(view('S1', 2)).toMatchObject({ stage: 'approved', vendor: { status: 'waiting' }, chosen: { id: 'ALT-TAXI' } })
    const done = view('S1', 3)
    expect(done.vendor?.status).toBe('confirmed')
    expect(done.vendor?.reply?.quote).toContain('09:00')
    expect(done.openRisks).toEqual(['APT-1'])
  })
})

it('S3 질문 후 답하면 영향 없음', () => {
  expect(view('S3', 1).question).toEqual({ text: '위탁 수하물이 있으신가요?', field: 'traveler.checked_bag' })
  expect(view('S3', 2)).toMatchObject({ stage: 'normal', question: null })
})

it('S4 정정되면 제안을 숨긴다', () => {
  expect(view('S4', 2)).toMatchObject({ stage: 'withdrawn', offer: null, openRisks: [] })
})

it('S5 거절하면 고른 대안을 보여 준다', () => {
  expect(view('S5', 2)).toMatchObject({ stage: 'rejected', chosen: { id: 'ALT-LIMO' }, rejection: { reason: 'cost_over' } })
})

it('S6 통과한 대안이 없으면 제안 없이 개입', () => {
  const v = view('S6', 1)
  expect(v).toMatchObject({ stage: 'intervene', chosen: null })
  expect(v.offer?.alternatives.some((a) => a.pass)).toBe(false)
})

function routePages(run: Run) {
  const runId = run.entry.id
  const r: Partial<Replay> = {
    run, runId, pos: 1, view: deriveView(run, 1, index.trip), actions: [], runs: { [runId]: run },
    weather: { linked: false } as Replay['weather'],
  }
  const props = { r: r as Replay, trip: index.trip, go: () => {}, demo: true }
  return [
    renderToStaticMarkup(createElement(AlternativesPage, props)),
    renderToStaticMarkup(createElement(ItineraryPage, { ...props, toast: () => {} })),
    renderToStaticMarkup(createElement(HomePage, props)),
  ]
}

it('S6 모든 이동편이 마감을 넘기면 홈·비교·일정 화면에 늦은 체크인 문의를 안내한다', () => {
  for (const html of routePages(runs.S6)) {
    expect(html).toContain('숙소에 늦은 체크인을 문의해 주세요.')
  }
})

it('택시가 마감을 넘겨도 다른 이동편이 예산만 초과하면 늦은 체크인을 권하지 않는다', () => {
  const run = structuredClone(runs.S6)
  const early = run.record.steps[0].shown.alternatives[0]
  early.reason = '예산 초과'
  early.arrive = '2027-05-24T22:55:00+09:00'
  for (const html of routePages(run)) expect(html).not.toContain('늦은 체크인')
})

it('약속과 예산을 함께 만족하는 후보가 없으면 제외 이유와 문의 초안만 안내한다', () => {
  const run = structuredClone(runs.S1)
  const step = run.record.steps[0]
  step.proposals = []
  for (const a of step.shown.alternatives) {
    a.pass = false
    a.reason = a.id === 'ALT-LIMO' ? '22:10 도착, 10분 지각' : '예산 초과'
  }
  const [html, itinerary] = routePages(run)
  expect(itinerary).not.toContain('늦은 체크인')
  expect(html).toContain('22:10 도착, 10분 지각')
  expect(html).toContain('예산 초과')
  expect(html).toContain('렌터카 업체에 보낼 문구 보기')
  expect(html).not.toContain('이동 계획이 정해졌어요')
  expect(html).not.toContain('늦은 체크인')
})

it('예산 1만 원이면 리무진 추천, 택시는 예산 초과로 제외', () => {
  expect(budgetVariants(runs, 'S1').map((r) => r.entry.id)).toContain('S1-b10000')
  const v = view('S1-b10000', 1)
  expect(v.offer?.recommended).toBe('ALT-LIMO')
  expect(v.offer?.alternatives.find((a) => a.id === 'ALT-TAXI')?.pass).toBe(false)
})

it('E14 업체 회신 마감이 지나면 시간 초과', () => {
  expect(view('E14', 2).vendor?.status).toBe('waiting')
  expect(view('E14', 3).vendor).toMatchObject({ status: 'timeout', card: '미해결' })
})

it('항공편 카드 그림: 도착지(제주·일본)와 도착 현지 시각(낮·밤)', () => {
  expect(heroScene('CJU', '2027-05-24T18:00:00+09:00', 'Asia/Seoul')).toEqual({ place: 'jeju', night: false })
  expect(heroScene('CJU', '2027-05-24T20:30:00+09:00', 'Asia/Seoul')).toEqual({ place: 'jeju', night: true })
  expect(heroScene('NRT', '2027-05-24T05:59:00+09:00', 'Asia/Tokyo')).toEqual({ place: 'japan', night: true })
  expect(heroScene('HND', '2027-05-24T06:00:00+09:00', 'Asia/Tokyo')).toEqual({ place: 'japan', night: false })
})

it('설정 화면: 같은 항공편 변경에서 옵션만 바꾼 기록을 찾는다', () => {
  const group = optionVariants(runs, 'S1').map((r) => r.entry.id).sort()
  expect(group).toEqual(expect.arrayContaining(['S1', 'S1-b10000', 'S10', 'S11']))
  const s1 = runs.S1.entry.options!
  const find = (o: object) => optionVariants(runs, 'S1').find((r) => sameOptions(r.entry.options!, { ...s1, ...o }))?.entry.id
  expect(find({ max_extra_cost: 10000 })).toBe('S1-b10000')
  expect(find({ preferred_transport: 'limousine' })).toBe('S11')
  expect(find({ max_extra_cost: 10000, max_transfers: 2 })).toBe('S10')
  expect(find({ max_transfers: 3 })).toBeUndefined()
  expect(view('S10', 1).offer?.alternatives.find((a) => a.id === 'ALT-BUS')?.reason).toBe('짐이 무거워 대중교통 제외')
})

it('폭우·강풍·모의 태풍을 구분하고 이동 보류 때는 대체 시간을 권하지 않는다', () => {
  for (const [id, label] of [['S26', '폭우'], ['S27', '강풍'], ['S28', '모의 태풍']]) {
    const v = view(id, 1)
    const advice = v.weather![0]
    const html = renderToStaticMarkup(createElement(WeatherNotice, { advice, tz: v.tz }))
    expect(html).toContain(label)
    expect(html).toContain('실제 날씨와 다를 수 있으니 특보는 기상청에서 확인')
    if (id === 'S27') {
      expect(html).toContain('09:30')
      expect(html).toContain('바람 최대 3m/s')
      expect(html).toContain('순간 최대 6m/s')
      expect(html).not.toContain('낮아져요')
    } else {
      expect(html).not.toContain('시작해 보는')
    }
    if (id === 'S28') {
      expect(html).toContain('실제 발령 아님')
      expect(html).toContain('지금은 이동을 추천하지 않아요')
    }
  }
})


it('같은 지역의 다음 날 예보 누락은 당일 모의 태풍 경고를 지우지 않는다', () => {
  expect(view('S31', 1).weatherMissing).toEqual(['애월 해안 산책'])
  const mixed = view('S32', 1)
  expect(mixed.weatherMissing).toEqual(['애월 야외 정원 입장권'])
  expect(mixed.weather).toMatchObject([{ item_id: 'APT-1', restrict_travel: true }])
  expect(view('S33', 1).weather).toMatchObject([{ hazards: ['폭우', '돌풍'], restrict_travel: false }])
  expect(view('S30', 2).weather).toEqual([])
})

it('같은 발표의 최신 근거만 표시하고 같은 일정 카드를 쌓지 않는다', () => {
  const run = structuredClone(runs.S27)
  const next = structuredClone(run.record.steps[0])
  next.shown.weather![0].suggested_gust_ms = 7
  run.record.steps.push(next)
  expect(deriveView(run, 2, index.trip).weather).toMatchObject([{ suggested_gust_ms: 7 }])
})
