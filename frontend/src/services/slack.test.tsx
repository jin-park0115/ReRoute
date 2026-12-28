import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { SlackPanel } from '../components/chat/SlackPanel'
import { SlackAccount } from '../components/chat/SlackAccount'
import { beginSlack, finishSlack, getSlackGroups, confirmCard, controlSlack, getSlackWatch, type SlackNotice, type SlackStatus } from './api'

const pending: SlackStatus = {
  phase: 'ready', active: false, ticket: 'private-ticket', error: null,
  channel: '제주여행', channel_id: 'C-TRIP-JEJU', live: false, last_ok: null, received: 0,
}
const render = (initial: SlackStatus) =>
  renderToStaticMarkup(<SlackPanel initial={initial} busy={false} onAction={() => {}} onConfirm={() => {}} />)

afterEach(() => vi.unstubAllGlobals())

it('감지 중에는 연결 상태와 조작 버튼을 남기고 조회 정보는 숨긴다', () => {
  const running: SlackStatus = { ...pending, live: true, connected: true, active: true, ticket: null,
    phase: 'running', events_enabled: true, range_label: '최근 7일', received: 4, history_count: 3 }
  for (const last_push of [null, '2027-05-24T14:00:02+09:00']) {
    const html = render({ ...running, last_push })
    expect(html).toContain('대화를 확인하고 있어요')
    expect(html).toContain('그만 보기')
    expect(html).toContain('Slack 연결 끊기')
    expect(html).not.toMatch(/마지막 확인|Slack 이벤트|누락 확인|시작 범위|이전 대화|새 메시지|조회 제한|절전/)
  }
  expect(render({ ...pending, live: true, events_enabled: true })).not.toContain('5분 간격')
})

it('지난 대화를 읽는 동안에는 기다려 달라고 알리고 결과가 없다고 하지 않는다', () => {
  const reading: SlackStatus = { ...pending, live: true, connected: true, active: true, ticket: null, phase: 'running',
    received: 0, tally: { skipped: 0, ignored: 0, found: 0, other: 0 }, reading: { done: 12, total: 40 } }
  const html = render(reading)
  expect(html).toContain('지난 대화를 확인하고 있어요')
  expect(html).toContain('조금만 기다려 주세요 · 40개 중 12개')
  expect(html).not.toContain('아직 정해진 변경은 없어요')
  expect(render({ ...reading, reading: { done: 0, total: 0 } })).not.toContain('0개')
  expect(render({ ...reading, reading: null })).not.toContain('기다려 주세요')
})

it('시작 전에 채널과 읽기 범위를 보여 주고 확인값을 노출하지 않는다', () => {
  const preview = render(pending)
  expect(preview).toContain('확인 시작')
  expect(preview).toContain('#제주여행')
  expect(preview).not.toContain('C-TRIP-JEJU')
  expect(preview).toContain('실제 Slack은 읽지 않아요')
  expect(preview).not.toContain('private-ticket')
  const live = render({ ...pending, live: true, connected: true })
  expect(live).toContain('최근 24시간')
  expect(live).toContain('대화방 사람들에게 알리고 동의를 받았어요')
  expect(live).toMatch(/type="submit" disabled/)
  expect(preview).not.toContain('동의를 받았어요')
})

it('실행 중에는 중지 버튼이 보이고 다시 시작할 수 없다', () => {
  const running = render({ ...pending, phase: 'running', active: true, ticket: null,
    received: 2, last_ok: '2027-05-24T14:00:02+09:00' })
  expect(running).toContain('그만 보기')
  expect(running).not.toContain('새 메시지')
  expect(running).not.toContain('기록 없음')
  expect(running).not.toContain('확인 시작')
})

it('상태 조회는 읽기 전용이고 시작은 확인값을 넣어 따로 요청한다', async () => {
  const fetcher = vi.fn(async (_path: string, _init: RequestInit) => Response.json(pending))
  vi.stubGlobal('fetch', fetcher)
  expect(await getSlackWatch()).toEqual(pending)
  await controlSlack('start', pending.ticket!)
  const [get, post] = fetcher.mock.calls
  expect(get[0]).toMatch(/\/slack\/watch$/)
  expect(get[1].body).toBeUndefined()
  expect(post[1].method).toBe('POST')
  expect(JSON.parse(String(post[1].body))).toEqual({ action: 'start', value: pending.ticket })
})

it('제안은 승인 버튼 없이 표시하고 합의가 들어오면 앱 시각과 근거를 구분한다', () => {
  const trip: SlackStatus = { ...pending, phase: 'running', active: true, ticket: null, received: 2 }
  const notice = {
    title: '친구와 저녁 약속', change: 'changed' as const, label: '제안', place: '',
    summary: 'Slack 20:00 / 앱 19:00', evidence: '#제주여행 · 동행자B · 14:02 · “저녁 8시로 하자”',
  }
  const proposal = render({ ...trip, notices: [{ ...notice, phase: 'proposed' }] })
  expect(proposal).toContain('의견 나누는 중')
  expect(proposal).not.toMatch(/바꾸기|승인/)
  const conflict = render({ ...trip, live: true, notices: [{ ...notice, phase: 'conflict' }] })
  expect(conflict).toContain('친구와 저녁 약속')
  expect(conflict).toContain('의견이 엇갈려 일정은 그대로 뒀어요')
  const confirmed = render({ ...trip, notices: [{ ...notice, label: '명시적 합의', phase: 'confirmed' }] })
  expect(confirmed).toContain('aria-live="polite"')
  expect(confirmed).toContain('합의했어요')
  // 지금 일정 → 대화에서 나온 시각 순서로, 화면 낭독기에도 어느 쪽인지 알린다
  expect(confirmed).toMatch(/지금 일정 <\/span>19:00.*→.*대화에서 나온 시각 <\/span>20:00/)
  expect(confirmed).toContain('동행자B · 14:02 · “저녁 8시로 하자”')
  expect(confirmed.match(/<article/g)).toHaveLength(1)
  const inferred = render({ ...trip, notices: [{ ...notice, label: '동의 미확인', phase: 'inferred' }] })
  expect(inferred).toContain('동의했는지는 분명하지 않아요')
  expect(inferred).not.toMatch(/바꾸기|승인|합의했어요/)
  const dated = render({ ...trip, notices: [{ ...notice, label: '명시적 합의', phase: 'confirmed',
    summary: 'Slack 21:00 / 앱 19:00 · 앱 기준일 2026-12-23', evidence: '#그룹 DM · 동행자B · 2026-12-22 16:21 (Asia/Seoul) · “좋아”' }] })
  expect(dated).toContain('</span>12/23 19:00')
  expect(dated).toContain('동행자B · 12/22 16:21 · “좋아”')
  expect(dated).not.toMatch(/앱 기준일|Asia\/Seoul/)
})

it('결정이 필요하면 루티가 묻고 고르기 버튼은 서버 번호만 보낸다', async () => {
  const trip: SlackStatus = { ...pending, phase: 'running', active: true, ticket: null, received: 1 }
  const asked = render({ ...trip, notices: [{
    title: '카약 투어', change: 'changed', label: '확인 전 단서', place: '', phase: 'clue',
    summary: 'Slack 시각 미확인 / 앱 10:30', evidence: '#제주여행 · 동행자A · 09:31',
    question: '카약 투어 시각이 05/25 08:00 · 05/25 20:00 중 언제인가요?',
    options: [{ choice_id: 'SLQ-a', label: '05/25 08:00' }, { choice_id: 'SLQ-b', label: '05/25 20:00' }],
  }] })
  expect(asked).toContain('중 언제인가요?</b>')
  expect(asked).toContain('05/25 20:00')
  expect(asked).not.toMatch(/승인|일정 바꾸기/)  // 고르기만, 반영은 확인 카드에서
  const fetcher = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ reply: 'ok' }))
  vi.stubGlobal('fetch', fetcher)
  await controlSlack('answer', 'SLQ-b')
  expect(JSON.parse(String(fetcher.mock.calls[0][1].body))).toEqual({ action: 'answer', value: 'SLQ-b' })
})

const agreement: SlackNotice = {
  title: '친구와 저녁 약속', change: 'changed', label: '명시적 합의', phase: 'confirmed', place: '',
  summary: 'Slack 20:00 / 앱 19:00', evidence: '#제주여행 · 동행자B · 14:02',
  card: { card_id: 'SLK-1', impact: '지각 위험이 있어요.' },
}
const review = (over: Partial<SlackNotice>) => render({
  ...pending, active: true, phase: 'running', ticket: null, notices: [{ ...agreement, ...over }],
})

it('명시적인 합의에만 앱에 반영할 작업과 영향, 거절 버튼을 한 번씩 표시한다', () => {
  expect(review({})).toContain('지각 위험이 있어요.')
  expect(review({}).match(/일정 바꾸기/g)).toHaveLength(1)
  expect(review({})).toContain('그대로 두기')
  expect(review({ change: 'new' })).toContain('일정에 추가')
  expect(review({ change: 'cancelled' })).toContain('일정에서 빼기')
  for (const phase of ['proposed', 'clue', 'inferred', 'withdrawn', 'conflict'] as const) {
    expect(review({ phase })).not.toMatch(/일정 바꾸기|그대로 두기/)
  }
  expect(review({ blocked: '꼭 지킬 일정이에요.' })).not.toContain('일정 바꾸기')
  expect(review({ resolution: 'applied' })).toContain('내 일정에 반영했어요')
  expect(review({ resolution: 'declined' })).toContain('기존 일정을 그대로 뒀어요')
  expect(review({ resolution: 'declined' })).not.toContain('일정 바꾸기')
})

it('업체 문의는 실제 연락과 구별하며 일정 바꾸기 버튼이 없다', () => {
  const html = review({ card: { card_id: 'SLK-2', impact: '업체 문의', type: 'vendor_request' } })
  expect(html).toContain('문의 기록 남기기')
  expect(html).toContain('실제로 연락하지는 않아요')
  expect(html).not.toContain('일정 바꾸기')
  expect(review({ resolution: 'simulated' })).toContain('예약은 그대로예요')
})

it('일정 변경 명령을 보내지 않고 카드 ID와 사용자 선택만 보낸다', async () => {
  const fetcher = vi.fn(async (_path: string, _init: RequestInit) => Response.json({ reply: '완료' }))
  vi.stubGlobal('fetch', fetcher)
  for (const ok of [true, false]) {
    await confirmCard('SLK-1', ok)
    const [path, init] = fetcher.mock.calls.at(-1)!
    expect(path).toMatch(/\/chat\/confirm$/)
    expect(JSON.parse(String(init.body))).toEqual({ card_id: 'SLK-1', ok })
  }
})

it('감지 시작 전에는 기간을 선택할 수 있고 지금부터가 기본이다', () => {
  const preview = render(pending)
  for (const option of ['지금부터', '최근 24시간', '최근 3일', '최근 7일', '날짜 고르기']) {
    expect(preview).toContain(option)
  }
  expect(preview).toMatch(/<input[^>]*checked=""[^>]*value="now"/)
})

it('기간과 직접 지정한 시작일은 감지 시작 요청에만 포함한다', async () => {
  const fetcher = vi.fn(async (_path: string, _init: RequestInit) => Response.json(pending))
  vi.stubGlobal('fetch', fetcher)
  for (const choice of ['now', '24h', '3d', '7d', '2027-05-24']) {
    await controlSlack('start', pending.ticket!, choice)
    expect(JSON.parse(String(fetcher.mock.calls.at(-1)![1].body))).toEqual({
      action: 'start', value: pending.ticket, lookback: choice,
    })
  }
  await controlSlack('select', '제주여행', '7d')
  expect(JSON.parse(String(fetcher.mock.calls.at(-1)![1].body))).toEqual({ action: 'select', value: '제주여행' })
})

it('연결 전에는 개인 계정 동의, 연결 후에는 기존 그룹 DM 선택만 보여 준다', () => {
  const view = (connected: boolean, selecting: boolean) =>
    renderToStaticMarkup(<SlackAccount connected={connected} selecting={selecting} busy={false} onAction={() => {}} />)
  expect(view(false, true)).toContain('Slack 계정 연결하기')
  expect(view(false, true)).toContain('참여 중인 모든 그룹 대화방')
  expect(view(false, true)).not.toContain('<select')
  expect(view(true, true)).toContain('확인할 그룹 대화방')
  expect(view(true, true)).not.toMatch(/<input|토큰|확인 시작/)
  expect(view(true, false)).not.toContain('<select')
  expect(view(true, false)).toContain('Slack 연결 끊기')
})

it('OAuth 코드는 POST 본문으로 전달하고 그룹 DM 조회와 감지 시작을 분리한다', async () => {
  const fetcher = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}))
  vi.stubGlobal('fetch', fetcher)
  await beginSlack()
  await finishSlack('state-value', 'one-time-code')
  await getSlackGroups()
  await controlSlack('select', 'G123')
  await controlSlack('disconnect')
  const requests = fetcher.mock.calls
  expect(requests.map(([path]) => path.slice(path.indexOf('/slack/')))).toEqual([
    '/slack/oauth/start', '/slack/oauth/finish', '/slack/groups', '/slack/watch', '/slack/watch',
  ])
  expect(requests.every(([, init]) => init.method === 'POST')).toBe(true)
  const bodies = requests.map(([, init]) => JSON.parse(String(init.body)))
  expect(bodies[1]).toEqual({ state: 'state-value', code: 'one-time-code' })
  expect(bodies[3]).toEqual({ action: 'select', value: 'G123' })
  expect(bodies[4].action).toEqual('disconnect')
})

it('여행 기간이 없을 때 모은 기획 기록을 원문 없이 보여 준다', () => {
  const running: SlackStatus = { ...pending, live: true, connected: true, active: true, ticket: null, phase: 'running',
    received: 3, history_count: 3, tally: { skipped: 0, ignored: 1, found: 0, planned: 2, other: 0 },
    plans: [{ summary: '1일차 19:00 · 저녁 · 흑돼지', who: '동행자A', at: '2026-12-21T14:00:00+09:00', agreed: ['동행자B'], objected: [] },
            { summary: '날짜 미정 · 신라호텔 · 숙소', who: '동행자B', at: '2026-12-21T14:01:00+09:00', agreed: [], objected: ['동행자C'] }] }
  const html = render(running)
  expect(html).toContain('대화에서 나온 계획')
  expect(html).toContain('아직 일정에는 넣지 않았어요')
  expect(html).toContain('1일차 19:00 · 저녁 · 흑돼지')
  expect(html).toContain('동행자A 제안 · 동행자B 동의')
  expect(html).toContain('동행자B 제안 · 동행자C 반대')
  expect(html).toContain('계획 2개')
  expect(html).not.toContain('여행 기간 밖이라 건너뜀')  // 0건이면 보이지 않는다
  expect(render({ ...running, plans: [] })).not.toContain('여행 기간이 아직 없어')
})

it('연결 유지는 개인 여행에서 선택할 수 있고 기본은 꺼져 있다', async () => {
  const ready = { ...pending, live: true, connected: true }
  expect(render(ready)).not.toContain('7일간 연결 유지')
  expect(render({ ...pending, can_remember: true })).not.toContain('7일간 연결 유지')
  const html = render({ ...ready, can_remember: true })
  expect(html).toContain('7일간 연결 유지 (선택)')
  const checks = html.match(/<input type="checkbox"[^>]*>/g)
  expect(checks).toHaveLength(2)
  expect(checks?.join('')).not.toContain('checked=""')
  const fetcher = vi.fn(async (_path: string, _init: RequestInit) => Response.json(pending))
  vi.stubGlobal('fetch', fetcher)
  await controlSlack('start', 'ticket', '2026-12-12', true, true)
  expect(JSON.parse(String(fetcher.mock.calls.at(-1)![1].body))).toEqual({
    action: 'start', value: 'ticket', lookback: '2026-12-12', consent: true, remember: true,
  })
  for (const action of ['stop', 'disconnect'] as const) {
    await controlSlack(action, '', '7d', true, true)
    expect(JSON.parse(String(fetcher.mock.calls.at(-1)![1].body))).not.toHaveProperty('remember')
  }
})

it('복구 오류 중에도 저장된 연결을 삭제할 수 있다', () => {
  const html = render({ ...pending, live: true, ticket: null, phase: 'error', recovery_error: true })
  expect(html).toContain('저장된 연결 지우기')
  expect(html).not.toContain('Slack 계정 연결하기')
})

it('감지를 시작해도 첫 저장이 확인될 때까지 연결 유지를 약속하지 않는다', () => {
  const html = render({ ...pending, live: true, connected: true, ticket: null, phase: 'running',
    active: true, remembered: false, checkpoint_failed: true })
  expect(html).toContain('연결 유지 정보가 저장됐는지 확인하지 못했어요')
  expect(html).not.toContain('이 여행에서 연결 유지 중')
})

it('미완료 등록은 자동 복구를 기다리는 대신 다시 연결할 수 있다', () => {
  const html = render({ ...pending, live: true, ticket: null, phase: 'error', error: 'Slack을 다시 연결해 주세요.' })
  expect(html).toContain('Slack을 다시 연결해 주세요.')
  expect(html).toContain('Slack 계정 연결하기')
  expect(html).not.toContain('저장된 연결 지우기')
})
