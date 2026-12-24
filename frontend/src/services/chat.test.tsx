// 챗봇 화면(#111): 서버 응답을 기록에 합치기, 대화 그리기, 409 구분. 서버는 부르지 않는다(가짜 응답만).
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { VendorReplies } from '../components/chat/VendorReplies'
import { WaitButton, type PageProps } from '../components/common/ui'
import { ItineraryPage } from '../pages/ItineraryPage'
import type { Replay } from '../hooks/useReplay'
import { HomePage } from '../pages/HomePage'
import { FlightNotice } from '../components/bookings/GmailNotice'
import { AlternativesPage } from '../pages/AlternativesPage'
import { decisionToast } from '../components/common/labels'
import type { WeatherPanelStatus } from '../types/records'
import { askedAgain, ChatLog } from '../components/chat/ChatLog'
import { SirenBubble } from '../components/chat/arrivals'
import { connectHint } from '../components/chat/ConnectHint'
import { PlaceNames } from '../components/chat/Emphasis'
import { ReplyBody } from '../components/chat/ReplyBody'
import { splitReply } from './chatText'
import { josa, plainAlternative, plainReply } from './plainText'
import { WeatherPanel } from '../components/chat/WeatherPanel'
import { WeatherRecommendation } from '../components/common/WeatherRecommendation'
import { deriveAlerts, openAlerts } from './alerts'
import type { ChatMessage, Item, RecordIndex, Run, ServerTrip, StateRecord } from '../types/records'
import { ApiError, confirmCard, mergeTrip } from './api'
import { parseLog } from './records'
import { delayWarning, deriveView, servedApproval } from './tripView'

const DIR = fileURLToPath(new URL('../../public/records', import.meta.url))
const read = (f: string) => readFileSync(join(DIR, f), 'utf-8')
const index = JSON.parse(read('index.json')) as RecordIndex
const load = (id: string): Run => {
  const entry = index.scenarios.find((e) => e.id === id)!
  return { entry, record: JSON.parse(read(entry.state)) as StateRecord, log: parseLog(read(entry.log)) }
}
const s1 = load('S1')
const first = s1.record.steps[0]

it('S5 추천 거절은 선호로만 표시하고 S1 승인만 일정에 반영한다', () => {
  function screens(run: Run) {
    const pos = 2
    const view = deriveView(run, pos, index.trip)
    const r = { view, run, pos, actions: [], runs: {}, weather: { linked: false } } as unknown as Replay
    const props = { r, go: () => {}, trip: index.trip, demo: true }
    return {
      home: renderToStaticMarkup(<HomePage {...props} />),
      compare: renderToStaticMarkup(<AlternativesPage {...props} />),
      plan: renderToStaticMarkup(<ItineraryPage {...props} toast={() => {}} />),
      toast: decisionToast(run.log[1], run.record.steps[1].event, view.openRisks.length),
    }
  }
  const run = load('S5')
  expect(run.log[1].decision).toBe('record_rejection')
  expect(run.log[1].reason).toContain('기존 일정 유지')
  const rejected = screens(run)
  expect(rejected.home).toContain('리무진 버스 쪽을 더 좋아한다고 기억할게요')
  expect(rejected.plan).toContain('리무진 버스')
  for (const text of Object.values(rejected)) {
    expect(text).toContain('기존 일정')
    expect(text).toContain('2건은 조정이 필요해요')
    expect(text).not.toMatch(/바꿨어요|변경한 일정|업체 회신을 기다|일정에 반영했어요|id="row-move"/)
  }
  const flight = screens(load('S9'))
  for (const text of [flight.home, flight.compare, flight.plan]) {
    expect(text).toContain('2건은 조정이 필요해요')
    expect(text).toContain('보낼 문구')
    expect(text).not.toContain('선호로만')
  }
  expect(flight.toast).toContain('2건은 조정이 필요해요')
  const cleared = load('S5')
  cleared.record.steps[1].items.forEach(i => {
    if (i.id === 'APT-1' || i.id === 'CAR-1') i.status = 'cancelled'
  })
  for (const text of Object.values(screens(cleared))) {
    expect(text).not.toContain('조정이 필요해요')
  }
  const approved = screens(s1)
  expect(approved.home).toContain('렌터카 업체의 확인을 기다리고 있어요')
  expect(approved.plan).toContain('내 일정에 반영했어요')
  expect(approved.toast).toContain('이동 계획을 일정에 반영했어요')
})

function renderSchedule(trip: ServerTrip) {
  const merged = mergeTrip(s1, 1, trip, true)!
  const view = deriveView(merged.run, merged.pos, index.trip)
  const r = { view, personalTrip: trip } as Replay
  return renderToStaticMarkup(<ItineraryPage r={r} go={() => {}} trip={index.trip} demo={false} toast={() => {}} />)
}

it('약속만 승인한 상태와 이동편까지 승인한 뒤의 일정은 다르다', () => {
  const after = '2027-05-24T22:30:00+09:00'
  const items = first.items.map(i => i.id === 'APT-1' ? { ...i, at: after } : i)
  const pending = server({ items, schedule_log: [{ item_id: 'APT-1', before: '2027-05-24T22:00:00+09:00', after }] })
  const before = renderSchedule(pending)
  expect(before).toContain('22:30')
  expect(before).toContain('시간 변경')
  expect(before).not.toContain('id="row-move"')
  expect(before).not.toContain('해솔 스테이 도착 예상')
  const rejected = renderSchedule({ ...pending, proposals: pending.proposals.map(p => ({ ...p, status: 'rejected' })) })
  expect(rejected).toContain('제안을 거절했어요')
  expect(rejected).not.toContain('id="row-move"')
  const ride = {
    proposal_id: first.proposals[0].proposal_id, alternative_id: 'ALT-LIMO', hotel_id: 'HTL-1', flight_id: 'FLT-1',
    airport_arrive: '2027-05-24T20:30:00+09:00', depart: '2027-05-24T20:50:00+09:00',
    arrive: '2027-05-24T22:10:00+09:00', cost: 5500, transfers: 1, pickup: {}, meeting_ids: ['APT-1'],
  }
  const approved = { ...first.proposals[0], status: 'approved' as const, alternative_id: ride.alternative_id }
  const reopened = { ...pending, instance_id: 'reopened', steps: [], approved_ride: ride, proposals: [approved] }
  const html = renderSchedule(reopened)
  for (const fact of ['22:30', '22:10', '리무진 버스', '5,500원', 'id="row-move"']) expect(html).toContain(fact)
  expect(html).not.toContain('이동 방법 선택')
  for (const status of ['withdrawn', 'pending_approval', 'rejected'] as const) {
    expect(renderSchedule({ ...reopened, proposals: [{ ...approved, status }] })).not.toContain('id="row-move"')
  }
})

it('날씨 장소 교체 시 이전 여행을 비우고 새 지점만 지도에 표시한다', () => {
  const step = load('S25').record.steps[0]
  const apt = step.items.find(i => i.id === 'APT-1')!
  const name = '승인한 전시관'
  const travel = server({ scenario_id: 'S25', items: [{ ...apt, name }], proposals: [],
    steps: [{ ...server().steps[0], shown: step.shown, after_event: step.after_event }],
    schedule_log: [{ item_id: apt.id, before: apt.at!, after: apt.at!, before_name: apt.name, after_name: name }],
  })
  const html = renderSchedule(travel)
  expect(html).toContain('장소 변경')
  expect(html).toContain('10:30')
  expect(html).not.toContain('택시')
  expect(html).not.toContain('data-view=')
  const located = { ...travel.items[0], place_coords: { latitude: 33.42, longitude: 126.39 } }
  expect(renderSchedule({ ...travel, items: [located] })).toContain('1번 승인한 전시관 일정 보기')
  expect(renderSchedule({ ...travel, items: [{ ...located, status: 'cancelled' }] })).not.toContain('data-view=')
})

it('실시간 예보는 조회 출처와 대안을 보이고 오류가 나면 과거 대안은 숨긴다', () => {
  const { items, shown } = load('S25').record.steps[0]
  const advice = { ...shown.weather![0], source_record_id: 'OPEN-METEO-example', area: '일본 도쿄' }
  const row = { item_id: advice.item_id, area: advice.area, checked: advice.issued_at,
    next_check: null, peak_pct: 70, advice }
  const render = (status: 'ok' | 'error') => renderToStaticMarkup(
    <WeatherPanel onChange={async () => true} items={items} tz="Asia/Tokyo" busy={false}
      data={{ trip_key: 'example', watches: [{ ...row, status }], now: advice.issued_at, areas: ['제주 애월', '일본 도쿄'], history: [] }} />)
  const html = render('ok')
  for (const part of ['일본 도쿄', 'https://open-meteo.com/', 'CC BY 4.0', '12:00', '30%']) {
    expect(html).toContain(part)
  }
  expect(html).not.toContain('예제 예보')
  expect(render('error')).toContain('다시 확인하고 있어요')
  expect(render('error')).not.toContain('30%')
  expect(render('ok')).not.toMatch(/끄기|중지/) // 예보는 항상 살펴본다
  // 추천이 있으면 이유와 주의는 하나씩만 펼치고 나머지는 '자세히'에 둔다. '그대로 둘게요' 뒤에는 접는다
  const card = { card_id: 'C1', kind: 'skip' as const, title: '일정은 빼는 걸 추천해요', reasons: ['첫 이유', '둘째 이유'], warnings: ['첫 주의', '둘째 주의'],
    place: null, selection: 'rule' as const, expires_at: advice.end, can_apply: true, can_retry: true, apply_label: '일정에서 빼기' }
  const weather = { recommend: async () => {}, recommendState: () => ({ asking: undefined, disabled: false, note: '' }) }
  const withCard = (status: 'ready' | 'dismissed') => renderToStaticMarkup(<WeatherPanel onChange={async () => true} items={items} tz="Asia/Tokyo" busy={false}
    recommendation={w => <WeatherRecommendation watch={w} weather={weather} onTrip={() => {}} />}
    data={{ trip_key: 'example', now: advice.issued_at, areas: [], history: [], watches: [{ ...row, status: 'ok', recommend: { key: 'K', status, card: status === 'ready' ? card : null } }] }} />)
  const [open, folded] = withCard('ready').split('<details')
  for (const part of ['일정은 빼는 걸 추천해요', '첫 이유', '첫 주의', '일정에서 빼기', '70%']) expect(open).toContain(part)
  for (const part of ['둘째 이유', '둘째 주의', '실제 날씨와 다를 수 있으니']) { expect(open).not.toContain(part); expect(folded).toContain(part) }
  expect(withCard('ready')).not.toContain('시작해 보는 건 어때요?')
  const asked = renderToStaticMarkup(<WeatherPanel onChange={async () => true} items={items} tz="Asia/Tokyo" busy={false}
    data={{ trip_key: 'example', now: advice.issued_at, areas: [], history: [], watches: [{ ...row, status: 'ok', unclear: true, recommend: { key: '', status: 'none', card: null } }] }} />).split('<details')[0]
  for (const part of ['야외 일정인가요?', '일본 도쿄 예보 기준', '네, 야외예요', '아니요, 실내예요', '70%']) expect(asked).toContain(part)
  expect(asked).not.toMatch(/추천|어때요/) // 답하기 전에는 권하지 않는다
  expect(withCard('dismissed')).toBe('')
})

it('지역을 모르는 야외 일정만 지역을 묻고, 물을 것이 없으면 날씨 칸을 숨긴다', () => {
  const { items } = load('S25').record.steps[0]
  const render = (asks?: string[]) => renderToStaticMarkup(<WeatherPanel onChange={async () => true} items={items} tz="Asia/Seoul" busy={false}
    data={{ trip_key: 'example', watches: [], asks, now: '2027-05-25T08:00:00+09:00', areas: ['제주 애월', '일본 도쿄'], history: [] }} />)
  expect(render()).toBe('') // 구버전 서버
  expect(render([])).toBe('')
  const { id } = items.find(i => i.name === '애월 해안 산책')!
  for (const part of ['애월 해안 산책', '일본 도쿄', '제주 애월', '어느 지역인가요?', '알려 주기']) expect(render([id])).toContain(part)
})
it('홈은 비 예보를 한 문장으로만 알리고 추천은 루티로 보내며, 정정·오류·중지 후에는 숨긴다', () => {
  const run = load('S25')
  const advice = { ...run.record.steps[0].shown.weather![0], source_record_id: 'OPEN-METEO-live', area: '일본 도쿄' }
  const view = deriveView(run, 0, index.trip)
  const target = view.items.find(i => i.id === advice.item_id)!
  target.outdoor = false
  target.location = '공원'
  const watch = { item_id: advice.item_id, area: advice.area, status: 'ok' as const, advice,
    next_check: null, checked: advice.issued_at, peak_pct: advice.peak_pct }
  function render(watches: WeatherPanelStatus['watches'], linked = true) {
    const data: WeatherPanelStatus = { trip_key: 'trip-A', now: advice.issued_at, areas: [advice.area],
      watches, history: [{ event_id: 'past', at: advice.issued_at, reason: '비', body: '과거 예보' }] }
    const r = { view, run, pos: 0, actions: [] as Replay['actions'], weather: { data, linked,
      recommendState: () => ({ asking: undefined, disabled: false, note: undefined }) } } as unknown as Replay
    return renderToStaticMarkup(<HomePage r={r} go={() => {}} trip={index.trip} demo={false} />)
  }
  const card = { card_id: 'C1', kind: 'skip' as const, title: '일정은 빼는 걸 추천해요', reasons: [], warnings: [], can_apply: true,
    place: null, selection: 'rule' as const, expires_at: advice.end, can_retry: true, apply_label: '일정에서 빼기' }
  const pick = (status: 'ready' | 'dismissed') => render([{ ...watch, recommend: { key: 'K1', status, card: status === 'ready' ? card : null } }])
  for (const html of [render([watch]), pick('ready')]) {
    for (const part of ['비 예보가 있어요', `${advice.name} · 루티에서`, '루티에서 확인하기']) expect(html).toContain(part)
    for (const part of ['Open-Meteo', '70%', '시작해 보는', '빼는 걸 추천', '일정에서 빼기']) expect(html).not.toContain(part)
  }
  const quiet = '비 예보가 있어요'
  expect(pick('dismissed')).not.toContain(quiet)
  expect(render([{ ...watch, advice: null, peak_pct: 20 }])).not.toContain(quiet)
  expect(render([{ ...watch, status: 'error' }])).not.toContain(quiet)
  expect(render([])).not.toContain(quiet)
  expect(render([watch], false)).not.toContain(quiet)
  target.at = advice.suggested_start!
  expect(render([watch])).not.toContain(quiet)
})

const AT = '2027-05-24T15:00:00+09:00'

/** S1 첫 소식까지 처리한 서버 상태 */
const server = (over: Partial<ServerTrip> = {}): ServerTrip => ({
  scenario_id: 'S1', mode: 'cached', tz: 'Asia/Seoul', items: first.items, proposals: first.proposals, notified: first.notified,
  steps: [{ after_event: first.after_event, decision: 'intervene', reason: '', llm_calls: 0, shown: first.shown }],
  preferences_log: [], chat: [], schedule_log: [], vendor_requests: [], ...over,
})
const step = (decision: ServerTrip['steps'][number]['decision'], reason = '') =>
  ({ after_event: 'API-1', decision, reason, llm_calls: 0, shown: { impact: null, alternatives: [], drafts: [] } })
const decided = (status: 'approved' | 'rejected') => first.proposals.map((p) => ({ ...p, status }))
const late = { item_id: 'APT-1', before: '2027-05-24T20:45:00+09:00', after: '2027-05-24T21:15:00+09:00' }
const moved = first.items.map((i) => (i.id === 'APT-1' ? { ...i, at: late.after } : i))
const viewOf = (trip: ServerTrip) => {
  const m = mergeTrip(s1, 1, trip)!
  return deriveView(m.run, m.pos, index.trip)
}

describe('mergeTrip: 챗봇이 바꾼 것을 다른 화면에', () => {
  it('장소와 시각을 바꾼 순서에 관계없이 두 표시를 남기고 되돌린 변경만 뺀다', () => {
    const item = first.items.find(i => i.id === late.item_id)!
    const place = { ...late, after: late.before, before_name: item.name!, after_name: '실내 전시관' }
    const later = { ...place, before: late.after, after: late.after }
    const undoTime = { ...late, before: late.after, after: late.before, undo: true }
    const undoPlace = { ...later, before_name: later.after_name, after_name: later.before_name, undo: true }
    const show = (schedule_log: ServerTrip['schedule_log'], at = late.after, name = place.after_name) => {
      const t = server({ schedule_log, items: [{ ...item, at, name }], scenario_id: 'custom', steps: [], proposals: [] })
      return viewOf(t).items[0]
    }
    expect(show([place, late]).schedule_change).toBe('장소·시간 변경')
    expect(show([late, later]).schedule_change).toBe('장소·시간 변경')
    expect(show([place, late, undoTime], late.before).schedule_change).toBe('장소 변경')
    expect(show([late, later, undoPlace], late.after, item.name).schedule_change).toBe('시간 변경')
    expect(show([place, undoPlace], late.before, item.name).chat_edited).toBeFalsy()
    expect(show([{ item_id: item.id, before: late.before, after: late.before }], late.before, item.name).chat_edited).toBeFalsy() // 장소만 정한 것
  })

  it('예약으로 새 여행을 만들면 예제의 제안이나 다음 소식을 이어 쓰지 않는다', () => {
    const items = first.items.filter((i) => i.id === 'HTL-1')
    const trip = server({ instance_id: 'new', scenario_id: 'custom', items, proposals: [], notified: [], steps: [] })
    const m = mergeTrip(s1, 1, trip)!
    expect(m.run.record.steps).toEqual([])
    expect(viewOf(trip)).toMatchObject({ items, offer: null, stage: 'normal' })
  })

  it('Gmail로 만든 여행은 서버가 처리한 소식을 질문·제안으로 보여 준다', () => {
    const news = { ...first.event, source: 'email' as const }
    const asked = { after_event: first.after_event, decision: 'hold' as const, reason: '질문: 렌터카 지점은 몇 시까지 차량을 인수할 수 있나요?',
      llm_calls: 0, shown: { impact: null, alternatives: [], drafts: [] }, event: news }
    const base = { instance_id: 'gmail', scenario_id: 'custom' }
    expect(viewOf(server({ ...base, proposals: [], steps: [asked] }))).toMatchObject({ stage: 'question' })
    const offered = server({ ...base, steps: [{ ...server().steps[0], event: news }] })
    expect(viewOf(offered).stage).toBe('intervene')
    expect(viewOf(server({ ...base, proposals: decided('approved'), steps: [{ ...server().steps[0], event: news }, step('apply_approved')] })).stage)
      .toBe('approved')
    // 위험이 남은 채 보류되면 홈 제목이 "예정대로"가 아니라 "확인이 필요해요"가 되도록 위험 목록이 남는다
    const held = { ...asked, reason: '검증 실패: 대안 ALT-TAXI는 통과 후보가 아님', shown: { ...server().steps[0].shown, alternatives: [], drafts: [] } }
    const v = viewOf(server({ ...base, proposals: [], steps: [held] }))
    expect(v.stage).toBe('normal')
    expect(v.impact?.at_risk.length).toBeGreaterThan(0)
    // Gmail 여행은 예제 운임이 없어 추천 이동편 대신 공항 택시 견적으로 안내한다
    const home = (trip: ServerTrip) => {
      const m = mergeTrip(s1, 1, trip)!
      const r = { view: deriveView(m.run, m.pos, index.trip), run: m.run, pos: m.pos, actions: [] as Replay['actions'],
        weather: { linked: false }, personalTrip: trip } as unknown as Replay
      return renderToStaticMarkup(<HomePage r={r} go={() => {}} trip={index.trip} demo={false} />)
    }
    const gmailHeld = server({ ...base, proposals: [], steps: [held], taxi_airports: { 'FLT-1': 'CJU' } })
    expect(home(gmailHeld)).toContain('확인이 필요한')
    expect(home(gmailHeld)).toContain('공항 택시 견적')
    expect(home(gmailHeld)).toContain('루티에서 확인하기')
    expect(home(gmailHeld)).not.toContain('내 일정에서 공항 택시')
    expect(home({ ...gmailHeld, taxi_airports: {} })).not.toContain('공항 택시 견적')
    // 항공편에 연결할 목적지가 없어도 직접 입력하는 방법을 안내한다
    const noTarget = { ...gmailHeld, items: gmailHeld.items.filter((i) => !['hotel', 'appointment'].includes(i.type)) }
    expect(home(noTarget)).toContain('출발지와 목적지')
  })

  it('녹화 파일 없는 Slack 여행의 내 일정에는 서버가 승인한 시각만 보인다', () => {
    const trip = { ...server({ scenario_id: 'S20', items: moved, schedule_log: [late], proposals: [], notified: [] }),
      slack: { phase: 'replay' } }
    expect(mergeTrip(s1, 1, trip)).toBeNull()
    const m = mergeTrip(s1, 1, trip, true)!
    expect(m.run.record.scenario_id).toBe('S20')
    expect(m.run.record.steps).toEqual([])
    const view = deriveView(m.run, m.pos, index.trip)
    expect(view.items.find(i => i.id === 'APT-1')).toMatchObject({ at: late.after, chat_edited: true })
    expect(view.offer).toBeNull()
    expect(mergeTrip(s1, 1, server({ scenario_id: 'S2' }), true)).toBeNull()
  })

  it('바꾼 약속 시각을 보여 주고 옛 시각 기준 위험은 세지 않는다', () => {
    const v = viewOf(server({ items: moved, schedule_log: [late] }))
    expect(v.items.find((i) => i.id === 'APT-1')).toMatchObject({ at: late.after, chat_edited: true })
    expect(v.openRisks).toEqual(['CAR-1'])
    expect(v.stage).toBe('intervene')
  })

  it('재계산으로 위험이 해소되면 최신 일정과 판단을 쓰고 녹화된 승인을 이어 붙이지 않는다', () => {
    const steps = [{
      ...server().steps[0], decision: 'silent_no_impact' as const, reason: '위험 해소',
      shown: { impact: null, alternatives: [], drafts: [] },
      personalized: { budget: null, decide_style: 'compare' as const },
    }]
    const trip = server({
      items: moved, schedule_log: [late], steps,
      proposals: first.proposals.map((p) => ({ ...p, status: 'withdrawn' })),
    })
    const merged = mergeTrip(s1, 1, trip)!
    const v = deriveView(merged.run, merged.pos, index.trip)
    expect(v.items.find((i) => i.id === 'APT-1')?.at).toBe(late.after)
    expect(v.offer).toBeNull()
    expect(v.openRisks).toEqual([])
    expect(merged.run.log[0].decision).toBe('silent_no_impact')
    expect(merged.run.record.steps).toHaveLength(1)
  })

  it('같은 공지의 이전 제안이 철회되면 새 제안 ID로 추천과 승인을 연결한다', () => {
    const source = first.after_event
    const withdrawn = { ...first.proposals[0], source_event_id: source, status: 'withdrawn' as const }
    const fresh = { ...first.proposals[0], source_event_id: source, proposal_id: 'PRP-recalculated' }
    const steps = [{ ...server().steps[0], personalized: { budget: null, decide_style: 'compare' as const } }]
    const v = viewOf(server({ items: moved, schedule_log: [late], steps, proposals: [withdrawn, fresh] }))
    expect(v.offer?.proposal).toMatchObject({ proposal_id: fresh.proposal_id, status: 'pending_approval' })
  })

  it('내 일정은 신고 이후 재계산한 체크인 위험과 이동 시간 미확인을 보여 준다', () => {
    const render = (delay_impact: ServerTrip['delay_impact']) => {
      const view = viewOf(server({ items: moved, schedule_log: [late], delay_impact }))
      return renderToStaticMarkup(<ItineraryPage r={{ view } as PageProps['r']} trip={index.trip}
        go={() => undefined} toast={() => undefined} demo={false} />)
    }

    const lateHotel = render({ at_risk: ['HTL-1'], unconfirmed: [] })
    expect(lateHotel).toContain('마감 초과 위험')
    expect(lateHotel).not.toContain('분 여유')
    const unknownHotel = render({ at_risk: [], unconfirmed: ['HTL-1'] })
    expect(unknownHotel).toContain('이동 시간 확인 필요')
    expect(unknownHotel).not.toContain('분 여유')
  })

  it('앞 일정에 60분 머문다고 볼 때만 늦는 일정은 확정된 위험과 다르게 보여 준다', () => {
    const v = viewOf(server({ items: moved, schedule_log: [late] }))
    const impact = { at_risk: ['CAR-1'], calc_steps: [], new_times: {}, unconfirmed: ['FLT-1', 'APT-1'] }
    const of = (id: string) => delayWarning({ ...v, impact, openRisks: ['CAR-1'] }, v.items.find((i) => i.id === id)!)
    expect([of('CAR-1'), of('APT-1'), of('FLT-1'), of('HTL-1')])
      .toEqual(['픽업 위험', '지각 가능 · 앞 일정 60분 가정', undefined, undefined])
    // 공항에서 나오는 시간을 알면(항공편이 없음) 이동 제안이 위험을 맡고, 이동편을 승인하면 가정도 거둔다
    const known = { ...impact, unconfirmed: ['APT-1'] }
    const label = (stage: 'intervene' | 'approved', id: string) =>
      delayWarning({ ...v, stage, impact: known, openRisks: ['CAR-1'] }, v.items.find((i) => i.id === id)!)
    expect([label('intervene', 'CAR-1'), label('intervene', 'APT-1'), label('approved', 'APT-1')])
      .toEqual([undefined, '지각 가능 · 앞 일정 60분 가정', undefined])
    // 내가 늦는다고 한 경우도 같은 표시를 쓴다
    const mine = { ...v, impact: null, delayImpact: { at_risk: [], unconfirmed: ['APT-1', 'HTL-1'], maybe: ['APT-1'] } }
    expect(['APT-1', 'HTL-1'].map((id) => delayWarning(mine, v.items.find((i) => i.id === id)!)))
      .toEqual(['지각 가능 · 앞 일정 60분 가정', '이동 시간 확인 필요'])
  })

  it('승인하면 다음 소식(업체 회신)도 이어지고, 바꾼 약속은 그대로 남는다', () => {
    const m = mergeTrip(s1, 1, server({
      items: moved, schedule_log: [late], proposals: decided('approved'), steps: [...server().steps, step('apply_approved')],
    }))!
    expect(m.pos).toBe(2)
    expect(deriveView(m.run, 2, index.trip)).toMatchObject({ stage: 'approved', chosen: { id: 'ALT-TAXI' } })
    const next = deriveView(m.run, 3, index.trip)
    expect(next.vendor?.status).toBe('confirmed')
    expect(next.items.find((i) => i.id === 'APT-1')?.at).toBe(late.after)
    expect(next.items.map((i) => i.id)).toEqual(first.items.map((i) => i.id)) // 순서도 그대로
  })

  it('다른 방법을 고르면 고른 대안을 보여 주고, 승인했을 때의 뒤 소식은 잇지 않는다', () => {
    const m = mergeTrip(s1, 1, server({
      proposals: decided('rejected'), steps: [...server().steps, step('record_rejection')],
      preferences_log: [{ proposal_id: first.proposals[0].proposal_id, reason: 'custom', chosen: 'ALT-LIMO' }],
    }))!
    expect(deriveView(m.run, m.pos, index.trip)).toMatchObject({ stage: 'rejected', chosen: { id: 'ALT-LIMO' } })
    expect(m.run.record.steps).toHaveLength(2)
  })

  it('취향으로 다시 계산한 추천을 보여 주고, 승인 뒤 소식에도 이어진다(#167)', () => {
    const proposals = first.proposals.map((p) => ({ ...p, alternative_id: 'ALT-LIMO' }))
    const alternatives = first.shown.alternatives.map((a) => (a.id === 'ALT-TAXI' ? { ...a, pass: false, reason: '예산 초과' } : a))
    const steps = [{ ...server().steps[0], shown: { ...first.shown, alternatives }, personalized: { budget: 10000, decide_style: 'compare' as const } }]
    const before = viewOf(server({ proposals, steps }))
    expect(before).toMatchObject({ stage: 'intervene', budget: 10000, chosen: { id: 'ALT-LIMO' } })
    expect(before.offer?.alternatives.find((a) => a.id === 'ALT-TAXI')?.reason).toBe('예산 초과')
    const m = mergeTrip(s1, 1, server({ proposals: proposals.map((p) => ({ ...p, status: 'approved' as const })), steps: [...steps, step('apply_approved')] }))!
    expect(deriveView(m.run, 3, index.trip)).toMatchObject({ vendor: { status: 'confirmed' }, chosen: { id: 'ALT-LIMO' } })
  })

  it('취향 재계산이 없어도 추천 이유를 유지하고, 추천을 고른 승인 대기 중에만 보여 준다', () => {
    const why = { title: '택시가 편하다고 하셔서 택시를 추천해요.', detail: '21:35 도착, 42,000원.' }
    const steps = [{ ...server().steps[0], shown: { ...first.shown, why } }]
    const m = mergeTrip(s1, 1, server({ steps }))!
    expect(m.run.record.steps[0].shown.why).toEqual(why)
    const html = (trip: ServerTrip, chosenId?: string) => {
      const merged = mergeTrip(s1, 1, trip)!
      const view = deriveView(merged.run, merged.pos, index.trip)
      if (chosenId) view.chosen = view.offer!.alternatives.find((a) => a.id === chosenId)! // 처음 선택된 후보만 바꾼다
      const r = { view, run: merged.run, pos: merged.pos, actions: [], runs: {} } as unknown as Replay
      return renderToStaticMarkup(<AlternativesPage r={r} go={() => {}} trip={index.trip} demo={false} />)
    }
    const shown = html(server({ steps }))
    expect(shown).toContain(why.title)
    expect(shown).toContain(why.detail)
    expect(shown).not.toContain('분 여유가 있어요')
    const approved = server({ proposals: decided('approved'), steps: [...steps, step('apply_approved')] })
    for (const hidden of [html(server({ steps }), 'ALT-LIMO'), html(approved), html(server())]) {
      expect(hidden).not.toContain(why.title)
      expect(hidden).toContain('분 여유가 있어요')
    }
  })

  it('지운 약속은 위험·지각 연락 초안에서 빠지고 다음 소식 뒤에도 지워진 채다(#167)', () => {
    const items = first.items.map((i) => (i.id === 'APT-1' ? { ...i, status: 'cancelled' as const } : i))
    const proposals = decided('approved')
    const m = mergeTrip(s1, 1, server({ items, proposals, steps: [...server().steps, step('apply_approved')], schedule_log: [{ ...late, after: null }] }))!
    for (const pos of [2, 3]) {
      const v = deriveView(m.run, pos, index.trip)
      expect(v.items.find((i) => i.id === 'APT-1')?.status).toBe('cancelled')
      expect(v.openRisks).not.toContain('APT-1')
      expect(v.offer?.drafts.map((d) => d.kind)).not.toContain('late_notice')
    }
  })

  it('적용되지 않은 행동(hold)은 단계로 세지 않는다', () => {
    expect(mergeTrip(s1, 1, server({ steps: [...server().steps, step('hold', '늦은 승인')] }))?.pos).toBe(1)
  })

  it('다른 여행이거나 서버가 화면보다 뒤면 반영하지 않는다', () => {
    expect(mergeTrip(s1, 1, server({ scenario_id: 'S5' }))).toBeNull()
    expect(mergeTrip(s1, 2, server())).toBeNull()
    expect(mergeTrip(load('S1-b10000'), 1, server())).toBeNull()
  })
})

it('승인된 시연 요청만 재생하고 거절 후 녹화된 확정은 이어 붙이지 않는다', () => {
  const rental = first.items.find((i) => i.type === 'rental')!
  const waiting = { ...rental, vendor_status: 'waiting' as const, demo_request_id: 'demo', reply_deadline: AT }
  const draw = (items: ServerTrip['items']) => renderToStaticMarkup(
    <VendorReplies items={items} tz="Asia/Seoul" busy={false} onReplay={() => undefined} />)
  expect(draw([waiting])).toContain('마감까지 무응답')
  expect(draw([{ ...waiting, demo_request_id: undefined }])).not.toContain('<button')
  const items = [{ ...waiting, vendor_status: 'declined' as const }]
  expect(draw(items)).not.toContain('<button')
  const result = mergeTrip(s1, 1, server({ items }))!
  expect(result.run.record.steps).toHaveLength(result.pos)
  const restored = mergeTrip(s1, 1, server({ items, steps: [], instance_id: 'saved' }))!
  expect(restored.run.record.initial.items).toEqual(items)
})

describe('ChatLog', () => {
  const draw = (chat: ChatMessage[], heldAt: number | null = null) =>
    renderToStaticMarkup(<ChatLog chat={chat} tz="Asia/Seoul" heldAt={heldAt} busy={false} onConfirm={() => undefined} />)
  const user: ChatMessage = { role: 'user', text: '렌터카 10시로 바꿔줘', at: AT }
  const card: ChatMessage = {
    role: 'assistant', text: '문자를 보낼게요', at: AT,
    card: { card_id: 'CARD-1', text: '문자를 보낼게요', buttons: ['바꾸기', '취소'], action: { type: 'vendor_request' } },
  }
  it('새로고침 때 마지막 카드의 버튼이 누락돼도 대화는 유지하고 임의로 승인하지 않는다', () => {
    for (const buttons of [undefined, null, '승인', [null], [' '], []]) {
      const broken = { ...card, card: { ...card.card, action: { type: 'booking_sync' }, buttons } } as unknown as ChatMessage
      const html = draw([user, broken])
      expect(html).toContain(user.text)
      expect(html).toContain(card.text)
      expect(html).toContain('확인 버튼을 불러오지 못했어요')
      expect(html).not.toContain('<button')
      expect(html).not.toContain('확인 필요')
      expect(draw([broken, user])).not.toContain('확인 버튼을 불러오지 못했어요')
    }
  })
  it('같은 예약인지 묻는 카드에만 구분 버튼이 보이고 다음 카드에서는 별도로 반영을 묻는다', () => {
    const ask = { ...card, text: '같은 예약인가요?', card: {
      ...card.card!, action: { type: 'booking_sync' }, buttons: ['같은 예약이에요', '다른 예약이에요'],
    } }
    const add = { ...ask, text: '새 예약을 추가할까요?', card: { ...ask.card, buttons: ['앱 일정에 반영', '취소'] } }
    const first = draw([user, ask])
    expect(first).toContain('같은 예약이에요')
    expect(first).toContain('다른 예약이에요')
    const next = draw([user, ask, add])
    expect(next).not.toContain('다른 예약이에요')
    expect(next).toContain('앱 일정에 반영')
    expect(next).toContain('취소')
  })
  it('Slack 감지 설정 안내만 숨기고 사용자 발화와 카드는 유지한다', () => {
    const setup = [
      'Slack 계정이 연결됐어요. 그룹 DM을 선택하고 감지 시작을 눌러 주세요.',
      '그룹 DM (C123)에서 읽을 범위를 선택하고 감지 시작을 눌러 주세요. 기본값은 지금부터예요.',
      '그룹 DM (C123) 감지를 시작했어요. 조회 범위는 ‘지금부터’예요.',
    ].map(text => ({ ...card, card: undefined, text }))
    expect(draw([user, ...setup])).toBe(draw([user]))
    expect(draw([{ ...user, text: setup[0].text }])).toContain(setup[0].text)
    expect(draw([{ ...card, text: setup[0].text }])).toContain('바꾸기')
  })
  it('외부 자료 대체 문구는 양쪽 말풍선과 지난 카드 표시까지 숨긴다', () => {
    const text = '외부 자료를 확인했어요. 자세한 내용은 원본에서 다시 확인해 주세요.'
    const hidden = { ...card, card: undefined, historical_card: true, text }
    expect(draw([user, { ...user, text }, hidden, hidden])).toBe(draw([user]))
    expect(draw([card, hidden])).not.toContain('확인 필요')
  })
  it('이동 제안의 현지 시각, 비용, 일정과 현재 카드의 지도만 표시한다', () => {
    const travel = { arrive: '2027-05-24T15:15:00Z', cost: 12000, kept: ['저녁 약속'], deadline: null, destination: 'A & B' }
    const proposal = { ...card, card: { ...card.card!, action: { type: 'user_approved' }, travel } }
    const html = draw([proposal])
    for (const text of ['00:15', '12,000원', '저녁 약속', '확인 필요', '내 일정에 반영', 'query=A%20%26%20B']) {
      expect(html).toContain(text)
    }
    expect(draw([proposal, user])).not.toContain('google.com/maps')
    travel.destination = ''
    expect(draw([proposal])).not.toContain('google.com/maps')
    expect(draw([{ ...card, card: { ...card.card!, action: { type: 'edit_item' } } }])).toContain('내 일정에 반영')
    const over = { ...card, card: { ...card.card!, buttons: ['예산 넘어도 추가', '취소'], action: { type: 'add_item', over_budget: true } } }
    expect(draw([over])).toContain('예산 넘어도 추가')
    expect(draw([over])).not.toContain('내 일정에 반영')
  })

  it('이동 대안의 순서와 추천을 표시하고 거절과 취소를 구분한다', () => {
    const travel = { arrive: '2027-05-24T15:15:00Z', cost: 12000, kept: null, deadline: null, destination: null }
    const travel_options = [
      { ...travel, name: '버스', cost: 3500, reason: '비용 절약', recommended: false },
      { ...travel, name: '택시', reason: '빠른 도착', recommended: true },
    ]
    const proposal = { ...card, card: { ...card.card!, action: { type: 'user_approved' }, travel, travel_options, reject_card_id: 'R' } }
    const html = draw([proposal])
    expect(html).toMatch(/1\. 버스.*3,500원.*00:15.*비용 절약.*2\. 택시.*추천.*빠른 도착/)
    for (const label of ['내 일정에 반영', '추천 거절하기', '취소']) expect(html).toContain(label)
    expect(draw([proposal, user])).not.toContain('<button')
    const reject = { ...card.card!, action: { type: 'user_rejected' } }
    expect(draw([{ ...card, card: reject }])).toContain('>거절하기</button>')
    const swap = draw([{ ...card, card: { ...reject, travel } }])
    expect(swap).toContain('추천 대신 이 방법 기억하기')
    expect(swap).not.toContain('내 일정에 반영')
  })

  it('택시 후보는 루티의 마지막 카드에서만 선택하고 좌표 입력창은 표시하지 않는다', () => {
    const choices = ['해솔 스테이 · 제주시', '해솔 스테이 · 서귀포시']
    const taxi = { ...card, text: '주소를 골라 주세요.', card: {
      ...card.card!, action: { type: 'airport_taxi' }, buttons: [], choices,
    } }
    const html = renderToStaticMarkup(<ChatLog chat={[taxi]} tz="Asia/Seoul" heldAt={null} busy={false}
      onConfirm={() => undefined} onChoose={() => undefined} />)
    for (const label of [...choices, '공항 택시 견적 선택', '취소']) expect(html).toContain(label)
    for (const label of ['위도', '경도', '저장', '날씨 대안 선택']) expect(html).not.toContain(label)
    expect(draw([taxi, user])).not.toContain('<button')
  })

  it('택시 조회와 승인 버튼을 구별하고 요금이 바뀐 경우 새 카드만 누를 수 있다', () => {
    const taxi = (label: string) => ({ ...card, text: '해솔 스테이', card: {
      ...card.card!, action: { type: 'airport_taxi' }, buttons: [label, '취소'],
    } })
    const query = taxi('예상 요금 조회')
    const save = taxi('다시 확인하고 저장')
    expect(draw([query])).toContain('예상 요금 조회')
    expect(draw([query])).not.toContain('다시 확인하고 저장')
    expect(draw([query, save, save], 2).match(/다시 확인하고 저장/g)).toHaveLength(1)
    expect(draw([query, save])).not.toContain('내 일정에 반영')
  })

  const done: ChatMessage = { role: 'assistant', text: '그새 바뀌어서 바꾸지 않았어요', at: AT }

  it('확인 카드는 마지막 말일 때만 누를 수 있고, 업체 요청은 실제로 보내지 않는다고 쓴다', () => {
    const open = draw([user, card])
    expect(open).toContain('>바꾸기</button>')
    expect(open).toContain('>취소</button>')
    expect(open).toContain('실제로 보내지 않아요')
    expect(draw([user, card, done])).not.toContain('<button')
    expect(draw([user, card, done])).toContain('처리했어요')
    expect(draw([user, card, user, done])).toContain('지난 안내')
  })

  it('409로 바뀌지 않은 답을 표시한다', () => {
    expect(draw([user, card, done], 2)).toContain('바뀌지 않았어요')
    expect(draw([user, card, done], 2)).not.toContain('처리했어요')
  })

  it('숙소 마감과 자정 이후 도착을 현지 날짜와 표시하고 열린 카드에서 문의 문구를 복사할 수 있다', () => {
    const hotel: ChatMessage = {
      ...card,
      card: {
        ...card.card!,
        hotel_checkin: { deadline: '2027-05-24T14:00:00Z', estimated_arrival: '2027-05-24T15:15:00Z', inquiry: '늦게 체크인할 수 있을까요?' },
      },
    }
    const open = draw([user, hotel])
    for (const s of ['체크인 마감', '5월 24일 23:00', '숙소 도착 예상', '5월 25일 00:15', '체크인 문의 문구 복사']) {
      expect(open).toContain(s)
    }
    expect(open).toContain('숙소에 미리 문의해 주세요')
    expect(draw([user, hotel, done])).not.toContain('숙소에 미리 문의해 주세요')
    expect(draw([user, hotel, done])).not.toContain('체크인 문의 문구 복사')
    expect(draw([user, card])).not.toContain('체크인 문의 문구 복사')
    hotel.card!.hotel_checkin!.deadline = null
    expect(draw([user, hotel])).toContain('확인 필요</dd>')
  })

  it('출처와 예약 준비 카드를 보여 준다', () => {
    const booking = load('S8').record.steps[0].shown.alternatives.find((a) => a.booking_card)!.booking_card!
    const html = draw([{ ...done, citations: [{ source_record_id: 'm1', quote: '20:00 마감', label: '받은 메일' }], booking_card: booking }])
    for (const s of ['출처 1개', '받은 메일', '20:00 마감', '예약할 때 필요한 정보', '실제로 예약할 수는 없어요', 'KE9002']) expect(html).toContain(s)
  })
})

describe('서버 응답', () => {
  afterEach(() => vi.unstubAllGlobals())
  const answer = (status: number, body: object) => vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(body), { status })))

  it('409는 이유와 함께 돌아오고, 404·429는 서버가 준 이유로 실패한다', async () => {
    answer(409, { reply: '이미 지난 시각이에요.', trip: server() })
    expect(await confirmCard('CARD-1', true)).toMatchObject({ held: true, reply: '이미 지난 시각이에요.' })
    answer(404, { detail: '없거나 이미 처리한 카드' })
    await expect(confirmCard('CARD-1', true)).rejects.toEqual(new ApiError(404, '없거나 이미 처리한 카드'))
  })
})


describe('사용자 여행 기록', () => {
  it('저장한 예산과 서버가 다시 계산한 제안으로 택시 기록을 교체한다', () => {
    const proposal = { ...first.proposals[0], proposal_id: 'PRP-instance', source_event_id: first.after_event, alternative_id: 'ALT-LIMO' }
    const latest = server({
      instance_id: 'private-trip', options: { max_extra_cost: 45000, max_transfers: 0 },
      proposals: [proposal],
    })
    const v = viewOf(latest)
    expect(v.offer?.proposal?.proposal_id).toBe('PRP-instance')
    expect(v.chosen?.id).toBe('ALT-LIMO')
    expect(v.budget).toBe(45000)
    expect(v.maxTransfers).toBe(0)
    expect(first.proposals[0].alternative_id).toBe('ALT-TAXI')
  })
})

it('선택이 비어 있는 날씨 대안 카드는 승인 버튼을 막고 보류는 둔다', () => {
  const card = { card_id: 'c1', text: '', buttons: ['앱 일정에 반영', '보류'],
    action: { type: 'weather_choice', index: null }, choices: ['09:30 앞당기기'] }
  const html = renderToStaticMarkup(
    <ChatLog chat={[{ role: 'assistant', text: '안내', card } as unknown as ChatMessage]} tz="Asia/Seoul"
      heldAt={null} busy={false} onChoose={() => {}} onConfirm={() => {}} />)
  expect(html).toMatch(/<button[^>]*disabled=""[^>]*>앱 일정에 반영/)
  expect(html).not.toMatch(/<button[^>]*disabled=""[^>]*>보류/)
})

it('날씨 대안 버튼은 채팅 문장과 함께 카드 ID와 항목 번호를 보낸다', () => {
  const card = { card_id: 'c9', text: '', buttons: ['앱 일정에 반영', '보류'],
    action: { type: 'weather_choice', index: 0 }, choices: ['12:00로 늦추기', '앱 일정에서 제외'] }
  const onChoose = vi.fn()
  const tree = ChatLog({ chat: [{ role: 'assistant', text: '안내', card } as unknown as ChatMessage], tz: 'Asia/Seoul',
    heldAt: null, busy: false, onChoose, onConfirm: () => {} })
  const buttons: { props: { onClick?: () => void } }[] = []
  const walk = (node: unknown): void => {
    if (Array.isArray(node)) return node.forEach(walk)
    const el = node as { type?: unknown; props?: { children?: unknown; 'aria-pressed'?: boolean } }
    if (!el?.props) return
    if (el.type === WaitButton && el.props['aria-pressed'] !== undefined) buttons.push(el as never)
    walk(el.props.children)
  }
  walk(tree)
  buttons[1].props.onClick?.()
  expect(onChoose).toHaveBeenCalledWith('2번', { card_id: 'c9', choice: 1 })
})

describe('루티 답변 가독성(1단계)', () => {
  const INDOOR = ['애월 해안 산책 · 10:30 대안',
    '1. [예제] 해안 전시실 · 10:35~11:15 · 0원 · 선택',
    '   가는 길 차 1분 · 대중교통 약 23분(시간표 기준)(오는 길은 다를 수 있어요)',
    '2. 12:00로 늦추기 · 보류',
    '‘1번 대중교통으로’처럼 말하면 그 출발 시각 기준 탈 노선과 시각을 다시 확인해요.',
    '갈 때 5분 · 올 때 5분 · 원래 일정 끝에 늦지 않게 최대 50분 머물 수 있어요(기본 관람 40분).',
    '번호로 다른 대안을 고르거나 보류할 수 있어요. 외부 예약은 변경되지 않아요.'].join('\n')
  const card = (index: number | null, choices = ['[예제] 해안 전시실 · 10:35~11:15 · 0원', '12:00로 늦추기']) => ({
    card_id: 'c1', text: INDOOR, buttons: ['앱 일정에 반영', '보류'], action: { type: 'weather_choice', index }, choices })
  const draw = (chat: ChatMessage[], onChoose?: () => void) => renderToStaticMarkup(
    <ChatLog chat={chat} tz="Asia/Seoul" heldAt={null} busy={false} onChoose={onChoose} onConfirm={() => {}} />)
  const bare = (html: string) => html.replace(/<\/?(?:strong|b)>/g, '') // 굵은 글씨는 따로 본다
  const say = (text: string, c?: unknown) => ({ role: 'assistant', text, card: c } as unknown as ChatMessage)

  it('열린 카드는 버튼과 같은 번호 줄을 빼고, 비교 설명은 그 버튼에 붙인다', () => {
    const html = bare(draw([say(INDOOR, card(0))], () => {}))
    expect(html).not.toContain('· 선택')
    expect(html).toMatch(/<button[^>]*>✓ 1\. \[예제\] 해안 전시실 · 10:35~11:15 · 0원<span[^>]*>가는 길 차 1분/)
    expect(html).toMatch(/<button[^>]*>2\. 12:00로 늦추기<\/button>/)
    expect(html).toMatch(/<p class="text-base font-semibold">애월 해안 산책 · 10:30 대안<\/p>/)
    expect(html).toContain('최대 50분 머물 수 있어요')  // 본문
    expect(html).toMatch(/text-xs[^>]*><p>‘1번 대중교통으로’처럼/)  // 안내는 아래 작은 글씨
    const none = bare(draw([say(INDOOR, card(null))], () => {}))
    expect(none).not.toContain('✓')
    expect(none).toMatch(/<button[^>]*disabled=""[^>]*>앱 일정에 반영/)
  })

  it('지난 카드·라벨이 다르거나 선택지가 없으면 번호 줄을 그대로 둔다', () => {
    const past = bare(draw([say(INDOOR, card(0)), say('다른 말')], () => {}))
    expect(past).toContain('1. [예제] 해안 전시실 · 10:35~11:15 · 0원 · 선택')
    expect(past).toContain('가는 길 차 1분')
    const other = bare(draw([say(INDOOR, card(0, ['다른 라벨', '12:00로 늦추기']))], () => {}))
    expect(other).toContain('1. [예제] 해안 전시실 · 10:35~11:15 · 0원 · 선택')
    expect(bare(draw([say(INDOOR, card(0, []))], () => {}))).toContain('2. 12:00로 늦추기 · 보류')
  })

  it('한 줄에 이어 붙은 답변을 나누고 조사를 맞춘다', () => {
    expect(plainReply('KE1207 도착이 18:00에서 20:30(으)로 바뀌었어요. 영향 있는 일정: 바른렌터카, 저녁 약속. 추천할 이동편은 아직 정하지 못했어요. 이동 대안을 물어봐 주세요.\n시연 기록 · 바른렌터카: 업체 확인 대기 중이에요.'))
      .toBe('KE1207 도착이 18:00에서 20:30으로 바뀌었어요.\n영향 받는 일정이에요.\n- 바른렌터카\n- 저녁 약속\n어떻게 이동할지는 아직 정하지 못했어요. 이동 방법이 궁금하면 물어봐 주세요.\n바른렌터카: 업체 확인 대기 중이에요. (체험용 예시)')
    expect(plainReply('RR901 도착이 10:40에서 19:40(으)로 바뀌었어요. 확인할 일정은 한라렌터카(픽업 시각 초과), 중문 스테이(체크인 마감 초과)이에요. 나머지 일정은 영향을 아직 확인하지 못했어요.'))
      .toBe('RR901 도착이 10:40에서 19:40으로 바뀌었어요.\n확인할 일정이에요.\n- 한라렌터카: 도착 전에 픽업 시각이 지나요\n- 중문 스테이: 도착하면 체크인이 끝나 있어요\n나머지 일정은 영향을 아직 확인하지 못했어요.')
    expect(josa("약속을(를) 21:00(으)로, 숙소을(를) 서울(으)로, '중문 스테이'은(는) 픽업 09:00(영업 시작)(으)로"))
      .toBe("약속을 21:00로, 숙소를 서울로, '중문 스테이'는 픽업 09:00(영업 시작)로")
  })
  it('이동 방법 설명은 카드에 없는 말만 남긴다', () => {
    expect(plainAlternative('조건 충족 · 42,000원 · 환승 0회 · 21:40 도착 · 추천(가장 빠른 도착)')).toBe('가장 빨리 도착해요')
    expect(plainAlternative('조건 충족 · 9,000원 · 환승 1회 · 22:10 도착')).toBe('')
    expect(plainAlternative('예산 초과(58,000원 > 50,000원)')).toBe('58,000원이라 예산 50,000원을 넘어요')
  })
  it('중요한 말만 굵게 하고 말하기 예시는 따로 떼어 보여 준다', () => {
    const show = (text: string) => renderToStaticMarkup(<PlaceNames value={['동문 흑돼지집']}><ReplyBody lines={splitReply(text).lines} /></PlaceNames>)
    expect(show('동문 흑돼지집: 19:00 → 21:00')).toContain('<b>동문 흑돼지집</b>: 19:00 → <strong class="text-warn">21:00</strong>')
    expect(show('10:00, 11:00, 12:00에 있어요').match(/<strong>/g)).toHaveLength(2)
    const help = show("무엇을 도와드릴까요? 예: '그 제안 싫어, 너무 비싸', '예산 3만 원으로'")
    expect(help).toContain('<p>무엇을 도와드릴까요?</p>')
    expect(help).toContain('>그 제안 싫어, 너무 비싸</span></li>')
    expect(help).toContain('>예산 3만 원으로</span></li>')
    const ask = show("승인을 기다리는 제안도 있어요. 정하셨으면 '승인해줘' 또는 '거절할게'라고 말씀해 주세요.")
    expect(ask).toContain('정하셨으면 골라 주세요.')
    expect(ask).toContain('>거절할게</span></li>')
  })
  it('구글 지도 주소만 링크로 바꾸고 긴 경로 줄은 항목 앞에서 나눈다', () => {
    const near = ['애월도서관 09:20~10:00 일정을 추가할까요? 총 미확인',
      '지역 중심(추정) → 택시 4분 → 애월도서관 → 3분 → 제주 애월 중심(추정) · 운임 10,400원(출발 시각 예측) · 갈 때 4분 · 올 때 3분 · 다음 일정에 늦지 않게 최대 67분 머물 수 있어요(기본 관람 40분). 영업시간은 같은 요일 기준(추정). 가는 길 차 4분 · 대중교통 약 13분(시간표 기준)(오는 길은 다를 수 있어요) · ‘대중교통으로’라고 하면 탈 노선과 시각을 확인해요.',
      '출처 https://maps.google.com/?cid=1&g_mp=abc · 외부 예약은 하지 않아요.',
      '비슷한 주소 https://maps.google.com.evil.test/x 와 https://example.com/maps'].join('\n')
    const html = bare(draw([say(near, { card_id: 'n', text: near, buttons: ['일정에 추가', '취소'], action: { type: 'add_item' } })]))
    expect(html).toContain('<a href="https://maps.google.com/?cid=1&amp;g_mp=abc" target="_blank" rel="noopener noreferrer"')
    expect(html.match(/<a /g)).toHaveLength(1)
    expect(html).toContain('https://maps.google.com.evil.test/x')
    for (const line of ['<p>지역 중심(추정) → 택시 4분 → 애월도서관 → 3분 → 제주 애월 중심(추정)</p>', '<p>운임 10,400원(출발 시각 예측)</p>',
      '<p>영업시간은 같은 요일 기준(추정).</p>', '<p>가는 길 차 4분 · 대중교통 약 13분(시간표 기준)(오는 길은 다를 수 있어요)</p>', '<p>외부 예약은 하지 않아요.</p>'])
      expect(html).toContain(line)
    expect(html).toContain('<p>‘대중교통으로’라고 하면 탈 노선과 시각을 확인해요.</p>')
  })

  it('선택 상태가 버튼과 다르거나 안내에 다른 정보가 섞이면 본문에 둔다', () => {
    const wrong = bare(draw([say(INDOOR, card(null))], () => {}))  // 본문은 1번 '선택', 버튼은 미선택
    expect(wrong).toContain('1. [예제] 해안 전시실 · 10:35~11:15 · 0원 · 선택')
    expect(wrong).toContain('2. 12:00로 늦추기 · 보류')
    expect(splitReply('가는 길\n‘취소’라고 하면 비용이 발생해요.\n출처 · 외부 예약은 하지 않아요. · 취소 수수료 5,000원').notes).toEqual([])
    const twice = splitReply('a\n외부 예약은 하지 않아요.\n외부 예약은 하지 않아요.')
    expect(twice.notes).toHaveLength(2)
    expect(bare(draw([say('a\n외부 예약은 하지 않아요.\n외부 예약은 하지 않아요.')]))).toContain('외부 예약은 하지 않아요.</p><p>외부 예약은')
  })

  it('지도 주소는 도메인·경로 경계를 지켜 링크로 만든다', () => {
    const hrefs = (t: string) => splitReply(t).lines.flat().filter((x) => typeof x !== 'string').map((x) => (x as { href: string }).href)
    expect(hrefs('https://google.com/maps/place/x https://www.google.com/maps?q=1 https://maps.google.com')).toEqual(
      ['https://google.com/maps/place/x', 'https://www.google.com/maps?q=1', 'https://maps.google.com'])
    expect(hrefs('https://www.google.com/mapsXYZ https://maps.google.com.evil.test/ https://maps.google.comx/')).toEqual([])
  })

  it('소제목, 목록, 강조만 해석하고 임의 HTML과 링크는 활성화하지 않는다', () => {
    const html = draw([say('## 참고 사항\n- **체크인** 15:00~23:00\n- <img src=x> [보기](javascript:test)')])
    for (const part of ['<h3', '<ul', '<li>', '<strong>체크인</strong>', '<strong>15:00~23:00</strong>', '&lt;img']) expect(html).toContain(part)
    expect(html).not.toMatch(/<img|<a /)
  })

  it('예전 근거 답변은 원문과 일치할 때만 정리하고 출처는 접어 둔다', () => {
    const label = 'ReRoute 예제 데이터 가정(HTL-1 checkin_until 23:00)'
    const quote = '미연락 시 위약금이 생길 수 있어요.'
    const text = '여행 자료에서 찾은 근거예요. 이 일정에 맞는 판단은 화면의 계산 결과를 따라 주세요.\n• "' + quote + '" (' + label + ')'
    const citations = [{ source_record_id: 'fk', label, quote }]
    const html = draw([{ ...say(text), citations }])
    expect(html).not.toContain('checkin_until')
    expect(html).toContain('일반적인 이용 안내(예시)')
    expect(html).toContain('일반적인 기준이에요')
    expect(html).toContain('<li>' + quote + '</li>')
    expect(html).toContain('출처 1개')
    expect(html).not.toContain('<details open')
    expect(draw([{ ...say(text.replace(quote, '다른 내용')), citations }])).toContain('다른 내용')
  })

  it('예약 원문과 일치하는 마감만 요약하고 최신 일정 안내는 출처 안에 둔다', () => {
    const quote = '체크인: 5월 24일 15:00~23:00 (23:00 이후 체크인 불가)'
    const text = quote + '\n\n예약 메일은 예약할 때 기준이에요. 최신 일정은 내 일정에서 확인해 주세요.'
    const citations = [{ source_record_id: 'mail', label: '해솔 스테이 예약 메일, 예약 당시 기준', quote }]
    const html = draw([{ ...say(text), citations }])
    const [body, sources] = html.split('<details')
    expect(body).toContain('예약 당시 기준')
    expect(body).toContain('해솔 스테이 체크인은 <strong>밤 11시까지</strong>')
    expect(body).not.toContain('최신 일정')
    expect(sources).toContain('최신 일정')
    expect(sources).toContain(quote)
    expect(draw([{ ...say(text.replace('15:00', '16:00')), citations }])).not.toContain('밤 11시까지')
  })

  it('짧은 답은 시간만 강조하고 내 말의 줄바꿈은 유지한다', () => {
    const html = draw([{ role: 'user', text: '안녕\n둘째 줄' } as ChatMessage, say('바른렌터카: 예약대로, 19:00 픽업이에요.')])
    expect(html).toContain('<p>바른렌터카: 예약대로, <strong>19:00</strong> 픽업이에요.</p>')
    expect(html).not.toContain('font-semibold')
    expect(html).toContain('안녕\n둘째 줄')
  })
})

describe('개인 Gmail 항공편 상태', () => {
  function screens(monitor: NonNullable<ServerTrip['gmail_monitor']>) {
    const run = load('S1')
    const view = deriveView(run, 0, index.trip)
    const r = { view, run, pos: 0, actions: [], weather: { linked: false },
      personalTrip: { gmail_monitor: monitor } } as unknown as Replay
    const props = { r, go: () => {}, trip: index.trip, demo: true }
    return {
      home: renderToStaticMarkup(<HomePage {...props} />),
      plan: renderToStaticMarkup(<ItineraryPage {...props} toast={() => {}} />),
      chat: renderToStaticMarkup(<FlightNotice monitor={monitor} />),
    }
  }

  it.each([
    [{ checking: true, watch: { status: 'active' as const } }, '확인하고 있어요'],
    [{ error: 'unavailable' as const }, '아직 확인하지 못했어요'],
    [{ notice: { flight: 'KE1207', unclear: true } }, /변경 내용(을 확인해 주세요| 확인 필요)/],
    [{ notice: { flight: 'KE1207', cancelled: true } }, '결항'],
  ] as const)('아직 안심할 수 없는 상태 %s', (monitor, label) => {
    const result = screens({ missing: [], ...monitor })
    for (const html of Object.values(result)) expect(html).toMatch(label)
    expect(result.home).not.toContain('예정대로')
    if ('notice' in monitor) expect(result.home).not.toContain('바뀐 게 있으면')
  })

  it('Gmail이 끊겨 있으면 확인하는 중이라고 하지 않는다', () => {
    for (const html of Object.values(screens({ missing: [], checking: true }))) expect(html).not.toContain('소식을 확인하고 있어요')
  })

  it.each([
    { calculated: false, cancelled: false, taxi: false },
    { calculated: true, cancelled: false, taxi: false },
    { calculated: true, cancelled: false, taxi: true },
    { calculated: true, cancelled: true, taxi: true },
  ])('비 예보와 Gmail 변경이 겹쳐도 홈에 항공편 제목, 당일 위험, 날씨 안내가 함께 나온다 %o', ({ calculated, cancelled, taxi }) => {
    const run = load('S1')
    const view = deriveView(run, 0, index.trip)
    const car = view.items.find(i => i.type === 'rental')!
    const next = { ...car, id: 'next-day', pickup_at: '2027-05-25T10:00:00+09:00' }
    const advice = load('S25').record.steps[0].shown.weather![0]
    if (calculated) view.impact = { at_risk: [car.id], calc_steps: [], new_times: {} }
    const warning = cancelled ? '픽업 재확인' : '픽업 시각 초과'
    const notice = { flight: 'KE1207', flight_id: view.flight!.id, before: view.flight!.arrive!,
      cancelled, after: cancelled ? undefined : '2027-05-24T20:40:00+09:00', warnings: { [car.id]: warning, [next.id]: '다음 날 픽업 확인' } }
    const r = { view: { ...view, items: [...view.items, next], weather: [advice] }, run, pos: 0, actions: [],
      weather: { linked: false }, personalTrip: { gmail_monitor: { missing: [], notice },
        taxi_airports: taxi ? { [view.flight!.id]: 'CJU' } : {} } } as unknown as Replay
    const html = renderToStaticMarkup(<HomePage r={r} go={() => {}} trip={index.trip} demo />)
    const title = html.match(/<h1[^>]*>(.*?)<\/h1>/s)?.[1]
    expect(title).toContain(cancelled ? 'KE1207 결항' : '20:40으로 늦어졌어요')
    expect(html).toContain(cancelled ? warning : '도착 전에 픽업 시각이 지나요')
    if (taxi && !cancelled) expect(html).toContain('공항 택시 견적')
    if (cancelled) expect(html).not.toContain('공항 택시 견적')
    expect(html).toContain(`${advice.name} · 루티에서 확인해 보세요.`)
    expect(html).not.toContain('다음 날 픽업 확인')
  })

  it.each([false, true])('개인 지각과 항공편 소식을 함께 알리되 결항은 제목에 남긴다 (결항 %s)', (cancelled) => {
    const run = load('S1')
    const view = deriveView(run, 0, index.trip)
    view.delayImpact = { at_risk: [view.items.find(i => i.type === 'appointment')!.id], unconfirmed: [] }
    const notice = { flight: 'KE1207', before: view.flight!.arrive!, cancelled, after: cancelled ? undefined : '2027-05-24T20:40:00+09:00' }
    const r = { view, run, pos: 0, actions: [], weather: { linked: false },
      personalTrip: { gmail_monitor: { missing: [], notice } } } as unknown as Replay
    const html = renderToStaticMarkup(<HomePage r={r} go={() => {}} trip={index.trip} demo />)
    expect(html.match(/<h1[^>]*>(.*?)<\/h1>/s)?.[1]).toContain(cancelled ? 'KE1207 결항' : '지각 영향')
    expect(html).toContain(cancelled ? '지각 영향' : '20:40으로 늦어졌어요')
    expect(html).toContain('루티에서 남은 일정과 다음 조치를 확인해 주세요')
  })

  it('귀국편 정시 복귀 뒤에도 출국편 경고를 유지하고 각 편의 근거를 구분한다', () => {
    const view = deriveView(load('S1'), 0, index.trip)
    const warnings = { [view.items.find(i => i.type === 'rental')!.id]: '픽업 시각 초과' }
    const outbound = { flight: 'KE1207', flight_id: view.flight!.id, before: view.flight!.arrive!,
      after: '2027-05-24T20:40:00+09:00', warnings }
    const back = { flight: 'KE1208', flight_id: 'return', before: '2027-05-27T14:00:00+09:00', after: '2027-05-27T14:00:00+09:00' }
    const result = screens({ missing: [], notice: { ...back, warnings }, notices: [back, outbound] })
    for (const html of Object.values(result)) expect(html).toContain('도착 전에 픽업 시각이 지나요')
    expect(result.plan).toContain('20:40')
    expect(result.home).not.toContain('예정대로')
    expect(result.chat).toContain('KE1208')
    expect(result.chat).toContain('KE1207')
    expect(result.chat.match(/도착 전에 픽업 시각이 지나요/g)).toHaveLength(1)
  })

  it('이동시간 미확정 시 같은 경고를 표시하고 정시 복귀 후 해제한다', () => {
    const run = load('S1')
    const view = deriveView(run, 0, index.trip)
    const car = view.items.find(i => i.type === 'rental')!
    const hotel = view.items.find(i => i.type === 'hotel')!
    const before = view.flight!.arrive!
    const warnings = { [car.id]: '픽업 시각 초과', [hotel.id]: '마감까지 80분 · 이동 확인' }
    const notice = { flight: 'KE1207', before, after: '2027-05-24T20:40:00+09:00', warnings, priority: '렌터카 업체에 먼저 문의하세요.' }
    const result = screens({ missing: [], notice })
    for (const html of [result.plan, result.home]) {
      expect(html).toContain('도착 전에 픽업 시각이 지나요')
      expect(html).toContain('19:00')
      expect(html).toContain('마감까지 80분')
    }
    expect(result.chat).toContain('마감까지 80분')
    expect(result.chat).toContain(notice.priority)
    expect(result.home).toContain('기존 예약은 그대로예요')
    expect(result.home).not.toContain(notice.priority)
    expect(result.home).not.toContain('예정대로')
    const onTime = screens({ missing: [], notice: { ...notice, after: before, warnings: {} } })
    expect(onTime.home).toContain('예정대로예요')
    expect(onTime.plan).not.toContain('도착 전에 픽업 시각이 지나요')
  })
})

it('Gmail 여행은 조회한 이름과 요금을 보여 주고 서버 제안을 승인할 수 있다', () => {
  const taxi = { ...first.shown.alternatives.find((a) => a.id === 'ALT-TAXI')!, name: '택시', travel_min: 17, cost: 9500, pass: true }
  const bus = { ...taxi, id: 'ALT-BUS', name: '대중교통', travel_min: 40, cost: null, pass: false, reason: '요금 미확인' }
  const proposal = { ...first.proposals[0], proposal_id: 'PRP-mail', alternative_id: 'ALT-TAXI', status: 'pending_approval' as const, source_event_id: 'mail' }
  const why = { title: '택시가 편하다고 하셔서 택시를 추천해요.', detail: '' }
  const trip = { ...first, scenario_id: 'custom', instance_id: 'gmail', mode: 'cached', tz: index.trip.tz, schedule_log: [], preferences_log: [],
    proposals: [proposal], traveler: { max_extra_cost: 30000, max_transfers: 2 }, steps: [{ after_event: 'mail', decision: 'intervene', reason: '', llm_calls: 0, personalized: {},
      event: { ...first.event, event_id: 'mail' }, shown: { ...first.shown, alternatives: [taxi, bus], recommended: 'ALT-TAXI', why } }] } as unknown as ServerTrip
  const merged = mergeTrip(s1, 0, trip, true)!
  const view = deriveView(merged.run, merged.pos, index.trip)
  const actions = servedApproval('S1', merged.run, view.offer?.proposal)
  expect(actions[0].event).toMatchObject({ type: 'user_approved', proposal_ref: 'PRP-mail' })
  expect(servedApproval('S1', merged.run, { ...proposal, status: 'approved' })).toEqual([])
  const r = { view, run: merged.run, runId: 'S1', pos: merged.pos, actions, runs: {} } as unknown as Replay
  const html = renderToStaticMarkup(<AlternativesPage r={r} trip={index.trip} go={() => {}} demo={false} />)
  expect(merged.run.log[0].at_risk).toEqual(first.shown.impact!.at_risk)
  for (const text of [why.title, '추가 예산 30,000원 · 환승 2회까지', '17분', '9,500원', '대중교통', '요금 미확인', '택시로 일정에 넣기']) expect(html).toContain(text)
  expect(html).not.toContain('NaN')
  // 출발 시각이 지나 만료된 제안은 다시 고를 수 없다
  const last = { after_event: 'API-1', decision: 'hold', reason: '공항 출발 예상 시각이 지나', llm_calls: 0, shown: { ...first.shown, alternatives: [], drafts: [], impact: null } }
  const gone = mergeTrip(s1, 0, { ...trip, proposals: [{ ...proposal, status: 'expired' }], steps: [...trip.steps, last] } as unknown as ServerTrip, true)!
  const expired = deriveView(gone.run, gone.pos, index.trip)
  expect(expired).toMatchObject({ stage: 'withdrawn', offer: null })
  expect(expired.last?.reason).toContain('출발 예상 시각이 지나')
  // 홈에는 필요한 이유만 보여 주고, 서버의 내부 점검 문구는 숨긴다
  const home = (view: typeof expired) => renderToStaticMarkup(<HomePage r={{ ...r, view, run: gone.run, pos: gone.pos,
    actions: [], weather: { linked: false } } as unknown as Replay} go={() => {}} trip={index.trip} demo />)
  expect(home(expired)).toContain('출발 예상 시각이 지나')
  const internal = home({ ...expired, last: { ...expired.last!, reason: '위험 일정과 대안 또는 초안 근거 확인 필요 · 22:00 숙소 체크인 마감' } })
  expect(internal).not.toContain('근거 확인 필요')
  expect(internal).toContain('최신 일정 기준으로 다시 확인해 주세요')
  // 수하물 질문에 답한 뒤 나온 제안은 원래 소식을 가리켜도 승인할 수 있다
  const [step] = trip.steps
  const question = { ...step, decision: 'hold', reason: '질문: 위탁 수하물이 있으신가요?', shown: last.shown }
  const answered = { ...step, after_event: 'API-1', event: undefined, shown: { ...step.shown, proposal_id: 'PRP-mail' } }
  const asked = mergeTrip(s1, 0, { ...trip, steps: [question, answered] } as unknown as ServerTrip, true)!
  expect(deriveView(asked.run, asked.pos, index.trip).offer?.proposal?.proposal_id).toBe('PRP-mail')
  expect(openAlerts(deriveAlerts(asked.run, asked.pos, index.trip.tz)).map((a) => a.proposal_id)).toEqual(['PRP-mail'])
})

it('개인 Gmail 지연 메일은 영향 계산을 보류해도 홈에서 예정대로라고 하지 않는다', () => {
  const run = load('S1')
  const view = deriveView(run, 0, index.trip)
  function render(notice?: NonNullable<NonNullable<Replay['personalTrip']>['gmail_monitor']>['notice']) {
    const personalTrip = { gmail_monitor: { missing: [], notice } } as unknown as Replay['personalTrip']
    const r = { view, run, pos: 0, actions: [] as Replay['actions'], weather: { linked: false }, personalTrip } as unknown as Replay
    return renderToStaticMarkup(<HomePage r={r} go={() => {}} trip={index.trip} demo={false} />)
  }
  const late = render({ flight: 'RR901', before: '2027-01-15T10:40:00+09:00', after: '2027-01-15T20:40:00+09:00',
    priority: '새 도착 시각 전에 이미 시작되거나 마감되는 일정: 19:00 약속(동행자에게 약속 시간 조정을 먼저 요청하세요.)' })
  expect(late).toContain('RR901 도착이')
  expect(late).toContain('20:40으로 늦어졌어요')
  expect(late).toContain('19:00 약속')
  expect(late).toContain('루티에서 확인하기')
  expect(late).not.toContain('예정대로예요')
  expect(render({ flight: 'RR901', cancelled: true })).toContain('결항')
  // 공항에서 나오는 시간을 몰라 확실히 늦는 일정만 찾은 경우: 메일 안내를 그대로 두고 그 일정에 표시한다
  const sure = structuredClone(run)
  const step = sure.record.steps[0]
  step.shown = { ...step.shown, alternatives: [], drafts: [],
    impact: { at_risk: ['CAR-1'], calc_steps: [], new_times: {}, unconfirmed: ['FLT-1'] } }
  step.proposals = []
  const known = deriveView(sure, 1, index.trip)
  expect(known.stage).toBe('normal')
  expect(known.openRisks).toEqual(['CAR-1'])
  const html = renderToStaticMarkup(<HomePage go={() => {}} trip={index.trip} demo={false} r={{ view: known, run: sure, pos: 1, actions: [],
    weather: { linked: false }, personalTrip: { taxi_airports: { CJU: '제주' }, gmail_monitor: { missing: [], notice: { flight: 'RR901',
      before: '2027-01-15T10:40:00+09:00', after: '2027-01-15T20:40:00+09:00', priority: '11:40 렌터카를 먼저 문의하세요.' } } } } as unknown as Replay} />)
  expect(html).toContain('20:40으로 늦어졌어요')
  expect(html).toContain('아래에서 확인이 필요한 일정을 살펴보세요')
  expect(html).not.toContain('공항 택시 견적')
  expect(html).toContain('픽업 위험')
  // 도착이 다시 앞당겨져 확실히 늦는 일정이 없어지면(계산 없이 보류) 이전 위험 표시를 거둔다
  const back = structuredClone(sure)
  const eased = structuredClone(step)
  eased.after_event = 'EVT-EASED'
  eased.event = { ...eased.event, event_id: 'EVT-EASED', before: eased.event.after, after: eased.event.before }
  eased.shown = { ...eased.shown, impact: null }
  back.record.steps = [back.record.steps[0], eased]
  back.log = [...back.log, { ...back.log[0], event_id: 'EVT-EASED', decision: 'hold', at_risk: [] }]
  expect(deriveView(back, 2, index.trip).openRisks).toEqual([])
  // 옮긴 뒤에도 늦는 일정은 서버가 새 시각으로 다시 계산한 결과라 계속 표시하고, 지운 일정만 뺀다
  for (const [change, want] of [[{ chat_edited: true, status: 'rescheduled' }, ['CAR-1']], [{ status: 'cancelled' }, []]] as const) {
    const edited = structuredClone(sure)
    Object.assign(edited.record.steps[0].items.find((i) => i.id === 'CAR-1')!, change)
    expect(deriveView(edited, 1, index.trip).openRisks).toEqual(want)
  }
  // 같은 지연 메일이 또 온 것은 새 소식이 아니다
  back.log[back.log.length - 1].decision = 'silent_duplicate'
  expect(deriveView(back, 2, index.trip).openRisks).toEqual(['CAR-1'])
  // 종류와 관계없이 홈과 내 일정 모두에 표시한다(숙소·입장권은 이동 제안이 없으면 빠졌다)
  for (const [id, label] of [['CAR-1', '픽업 위험'], ['APT-1', '지각 예상'], ['HTL-1', '마감 초과 위험'], ['TKT-9', '지각 예상']]) {
    const one = structuredClone(sure)
    const at = one.record.steps[0].items.find((i) => i.id === 'APT-1')!.at
    for (const items of [one.record.initial.items, one.record.steps[0].items]) items.push({ id: 'TKT-9', type: 'ticket', name: '야간 공연', at, status: 'booked' } as Item)
    one.record.steps[0].shown.impact!.at_risk = [id]
    const r = { view: deriveView(one, 1, index.trip), run: one, pos: 1, actions: [], weather: { linked: false } } as unknown as Replay
    expect(renderToStaticMarkup(<HomePage go={() => {}} trip={index.trip} demo r={r} />), id).toContain(label)
    expect(renderToStaticMarkup(<ItineraryPage go={() => {}} trip={index.trip} demo r={r} toast={() => {}} />), id).toContain(label)
  }
  expect(render()).toContain('예정대로예요')
})

it('영향 계산이 보류된 지연 메일은 도착 전 일정을 목록에 표시하고, 계산했으면 그 결과를 따른다', () => {
  const home = (run: Run, pos: number, notice?: object) => {
    const r = { view: deriveView(run, pos, index.trip), run, pos, actions: [], weather: { linked: false },
      personalTrip: { gmail_monitor: { missing: [], notice } } } as unknown as Replay
    return renderToStaticMarkup(<HomePage r={r} go={() => {}} trip={index.trip} demo />)
  }
  const s1 = load('S1')
  const [step] = s1.record.steps
  const held: Run = { ...s1, record: { ...s1.record, steps: [{ ...step, ...s1.record.initial, shown: { ...step.shown, impact: null, alternatives: [], drafts: [] } }] },
    log: s1.log.map((l) => l.event_id === step.after_event ? { ...l, decision: 'hold', reason: '공항 수하물 소요 시간 확인 필요' } : l) } as Run
  const notice = (after: string) => ({ flight: 'KE1207', before: '2027-05-24T18:00:00+09:00', after })
  const late = home(held, 1, notice('2027-05-24T20:30:00+09:00'))
  expect(late).toContain('변경 필요') // 19:00 픽업
  expect(late).not.toContain('지각 예상') // 20:45 약속은 새 도착 뒤
  // S3: 19:10 도착, 19:00 픽업이지만 20:00 마감 전이라 위험 없음으로 계산했다
  expect(home(load('S3'), 2, notice('2027-05-24T19:10:00+09:00'))).not.toContain('변경 필요')
})

it('내 일정은 늦어진 비행기 도착을 먼저 보이고, 도착 전에 잡혀 있던 일정을 그 뒤에 둔다', () => {
  const day = (t: string) => `2027-05-24T${t}:00+09:00`
  const s1 = load('S1')
  const [step] = s1.record.steps
  const plan = (car: object) => {
    const items = [
      { id: 'FLT-1', type: 'flight', status: 'booked', flight: 'RR901', location: 'CJU', arrive: day('10:40') },
      { id: 'CAR-1', type: 'rental', status: 'booked', name: '한라렌터카 노형점', pickup_at: day('14:30'), closes: '21:00', ...car },
      { id: 'USR-1', type: 'appointment', status: 'booked', name: '동문 흑돼지집', at: day('19:00') },
      { id: 'HTL-1', type: 'hotel', status: 'booked', name: '숙소', checkin_until: day('22:00') },
    ] as Item[]
    const run = { ...s1, record: { ...s1.record, steps: [{ ...step, items, proposals: [], shown: { impact: null, alternatives: [], drafts: [] },
      event: { ...step.event, flight: 'RR901', before: day('10:40'), after: day('20:40') } }] },
      log: [{ ...s1.log[0], decision: 'hold', reason: '공항 수하물 소요 시간 확인 필요' }] } as unknown as Run
    const r = { view: deriveView(run, 1, index.trip), run, pos: 1, actions: [], weather: { linked: false },
      personalTrip: { gmail_monitor: { missing: [], notice: { flight: 'RR901', before: day('10:40'), after: day('20:40') } } } } as unknown as Replay
    return renderToStaticMarkup(<ItineraryPage r={r} go={() => {}} trip={index.trip} demo toast={() => {}} />)
  }
  const order = (html: string) => [...html.matchAll(/id="row-([^"]+)"/g)].map((m) => m[1])
  const html = plan({})
  expect(order(html)).toEqual(['FLT-1', 'CAR-1', 'USR-1', 'HTL-1'])
  expect(html).toMatch(/<s[^>]*>14:30<\/s>/)
  expect(html).toMatch(/<s[^>]*>19:00<\/s>/)
  expect(html).toContain('변경 필요')
  expect(html).toContain('연락 필요')
  expect(html).not.toContain('마감 초과 위험') // 22:00 체크인은 도착 뒤
  // 업체가 확정했어도 도착 전이면 같다. 이미 물어본 픽업은 회신 대기로 보인다
  expect(plan({ status: 'rescheduled', vendor_status: 'confirmed' })).toContain('변경 필요')
  expect(plan({ vendor_status: 'waiting' })).toContain('업체 회신 대기')
  // 도착 뒤로 정한 픽업은 시각 순서대로, 취소선 없이
  const fixed = plan({ status: 'rescheduled', vendor_status: 'confirmed', pickup_at: day('21:00') })
  expect(order(fixed)).toEqual(['FLT-1', 'USR-1', 'CAR-1', 'HTL-1'])
  expect(fixed).not.toContain('변경 필요')
})

it('업체까지 걸리는 시간을 몰라 계산하지 못한 렌터카는 홈에서 확인이 필요하다고 표시한다', () => {
  const day = (t: string) => `2027-01-15T${t}:00+09:00`
  const s1 = load('S1')
  const [step] = s1.record.steps
  const home = (after: string, extra: Record<string, string> = {}, car: Partial<Item> = {}) => {
    const items = [
      { id: 'FLT-1', type: 'flight', status: 'booked', flight: 'RR901', location: 'CJU', arrive: day('10:40') },
      { id: 'CAR-1', type: 'rental', status: 'booked', name: '한라렌터카 노형점', pickup_at: day('14:30'), closes: '21:00', ...car },
    ] as Item[]
    const run = { ...s1, record: { ...s1.record, steps: [{ ...step, items, proposals: [],
      shown: { impact: { at_risk: [], calc_steps: ['렌터카 셔틀 소요 시간 확인 필요'], new_times: { 'FLT-1': after, ...extra } }, alternatives: [], drafts: [] },
      event: { ...step.event, flight: 'RR901', before: day('10:40'), after, occurred_at: day('08:00') } }] },
      log: [{ ...s1.log[0], decision: 'hold', reason: '확인 필요' }] } as unknown as Run
    const r = { view: deriveView(run, 1, index.trip), run, pos: 1, actions: [], weather: { linked: false } } as unknown as Replay
    return renderToStaticMarkup(<HomePage r={r} go={() => {}} trip={index.trip} demo />)
  }
  const text = '비행기 도착 20:40 · 21:00 마감 전에 갈 수 있는지 업체에 확인해 주세요'
  expect(home(day('20:40'))).toContain(text)
  expect(home(day('12:40'))).not.toContain('갈 수 있는지') // 도착이 픽업보다 이르면 그대로
  expect(home(day('20:40'), { rental_counter: day('20:55') })).not.toContain('갈 수 있는지') // 계산했으면 그 결과를 따른다
  expect(home(day('20:40'), {}, { vendor_status: 'waiting' })).not.toContain('갈 수 있는지') // 이미 업체에 물어봤다
})

it('왕복이면 늦어진 편에만 새 도착 시각을 쓴다', () => {
  const day = (d: number, t: string) => `2027-05-${d}T${t}:00+09:00`
  const s1 = load('S1')
  const [step] = s1.record.steps
  const items = [
    { id: 'OUT', type: 'flight', status: 'booked', flight: 'RR901', location: 'CJU', arrive: day(24, '10:40') },
    { id: 'BACK', type: 'flight', status: 'booked', flight: 'RR902', location: 'GMP', arrive: day(26, '18:00') },
  ] as Item[]
  const screens = (...news: [string, string][]) => {
    const steps = news.map(([flight, after], k) => ({ ...step, after_event: `E${k}`, items, proposals: [],
      shown: { impact: null, alternatives: [], drafts: [] }, event: { ...step.event, flight, after, occurred_at: day(23, '09:00') } }))
    const run = { ...s1, record: { ...s1.record, steps }, log: steps.map((s) => ({ ...s1.log[0], event_id: s.after_event, decision: 'hold', reason: '확인 필요' })) } as unknown as Run
    const view = deriveView(run, steps.length, index.trip)
    const r = { view, run, pos: steps.length, actions: [], weather: { linked: false } } as unknown as Replay
    const props = { r, go: () => {}, trip: index.trip, demo: true }
    return { view, home: renderToStaticMarkup(<HomePage {...props} />), plan: renderToStaticMarkup(<ItineraryPage {...props} toast={() => {}} />) }
  }
  const out = screens(['RR901', day(24, '20:40')])
  expect(out.view.arrivals).toEqual({ OUT: day(24, '20:40'), BACK: day(26, '18:00') })
  expect(out.plan).toContain('5월 24일(월) – 5월 26일(수)')
  expect(out.plan).not.toContain('id="row-BACK"') // 오는 편은 26일 목록에 있다
  // 오는 편이 늦어져도 홈 카드의 가는 편은 예약한 시각 그대로다
  const back = screens(['RR902', day(26, '21:00')])
  expect(back.view.arrival).toBe(day(24, '10:40'))
  expect(back.home).toContain('10:40')
  expect(back.home).toContain('예정대로 도착')
  // 둘 다 늦어지면 각자의 새 시각
  expect(screens(['RR901', day(24, '20:40')], ['RR902', day(26, '21:00')]).view.arrivals).toEqual({ OUT: day(24, '20:40'), BACK: day(26, '21:00') })
})

describe('바깥 소식', () => {
  it('소식은 온 때의 대화 자리에 끼고 뒤에 나눈 말은 그 아래로 이어진다', () => {
    const chat = [{ role: 'user', text: '첫말' }, { role: 'assistant', text: '둘째말' }] as ChatMessage[]
    const html = renderToStaticMarkup(<ChatLog chat={chat} tz="Asia/Seoul" heldAt={null} busy={false} onConfirm={() => undefined}
      before={at => at === 1 ? <p>결항 소식</p> : null} />)
    expect(html.indexOf('첫말')).toBeLessThan(html.indexOf('결항 소식'))
    expect(html.indexOf('결항 소식')).toBeLessThan(html.indexOf('둘째말'))
  })
  it('급한 소식이 있을 때만 루티가 사이렌 말풍선으로 말한다', () => {
    expect(renderToStaticMarkup(<SirenBubble say={null} onOpen={() => undefined} />)).toBe('')
    expect(renderToStaticMarkup(<SirenBubble say={['RR901편이', '결항됐어요!']} onOpen={() => undefined} />))
      .toContain('aria-label="긴급 소식. RR901편이 결항됐어요! 눌러서 확인하기"')
  })
  it('쓰던 Gmail 연결이 끊기면 다시 연결하라고 알리고, 잠깐 다시 시도하는 동안은 알리지 않는다', () => {
    const at = (status: string) => ({ instance_id: 'i', gmail_monitor: { watch: { status } } }) as unknown as Parameters<typeof connectHint>[0]
    expect(connectHint(at('stopped'))?.kind).toBe('broken')
    expect(connectHint(at('retry'))).toBeNull()
  })
  it('업체 문의는 체험용 말 대신 적어 둘 뿐 보내지 않는다고 말한다', () => {
    expect(plainReply('제안 PRP-EVT-S38-1 거절(custom), 기존 일정 유지 · 리무진 버스 선택(4,500원, 22:18 숙소 도착 예상)'))
      .toBe('리무진 버스를 더 좋아한다고 기억할게요. 4,500원, 숙소에는 22:18쯤 도착해요. 기존 일정과 예약은 그대로예요.')
    expect(plainReply('제안 PRP-1 거절(cost_over), 기존 일정 유지')).toBe('추천을 받지 않았어요. 기존 일정과 예약은 그대로예요.')
    expect(plainReply('승인 적용')).toBe('앱 일정에 반영했어요.')
    expect(plainReply('한라렌터카는 업체 예약이라 업체에 아래 문자를 보낼게요(시연용 모의 발송, 실제로 보내지 않아요).\n"문의"'))
      .toBe('한라렌터카는 업체 예약이라 업체에 보낼 문의를 적어 둘게요. 실제로 보내지는 않아요.\n"문의"')
  })
  it('답하기 전에 다시 온 같은 질문은 마지막 것만 보이고, 답한 뒤 다시 온 질문은 둘 다 남는다', () => {
    const ask = (text: string) => ({ role: 'assistant', text, historical_card: true }) as unknown as ChatMessage
    const chat = [ask('가'), ask('나'), ask('가'), { role: 'assistant', text: '그대로 둘게요' } as ChatMessage, ask('가')]
    expect(chat.map((_, i) => askedAgain(chat, i))).toEqual([true, false, false, false, false])
  })
})
