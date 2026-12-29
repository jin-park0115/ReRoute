// 서버(#110, Render #125) 연결. 주소는 빌드 환경변수 VITE_API_URL로 받는다. 없거나 꺼져 있으면 화면은 기록 재생만 한다.
// 시연 암호(X-Demo-Key)는 화면 코드에 넣지 않는다: 화면에서 부르는 서버는 항상 녹화 재생(cached)이다.
import { authHeaders, forget, personal, readSession, remember, withTripScope, type Scope } from './session'
import { forgetGmail } from './googleAuth'
import type { OptionName, Traveler } from './onboarding'
import { clearPeriod, loadPeriod, periodQuery, savePeriod, type TripPeriod } from './tripPeriod'
import type { BookingRecord, GmailWatch, PlaceCategory, PlaceRecommendations, Proposal, Run, RunLogLine, ServerStep, ServerTrip, Step, TripEvent, WeatherPanelStatus } from '../types/records'

export const API_URL = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')

/** 서버가 거절한 요청. message는 서버가 준 이유(detail) */
export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}

// 탭에는 선택한 여행 ID만 둔다. 일정과 대화는 해당 계정에서 다시 읽는다.
const revisions = new Map<string, number>()
const customKey = 'reroute.active.custom.' + API_URL
let active: Scope | undefined = personal && typeof sessionStorage !== 'undefined'
  ? JSON.parse(sessionStorage.getItem(customKey) ?? 'null') ?? undefined : undefined

// HTTPS 로컬 프록시에서만 여행 탭을 구분한다. Slack 토큰은 브라우저로 오지 않는다.
function localTab(): Record<string, string> {
  if (API_URL !== '/api' || typeof window === 'undefined' || !['127.0.0.1', 'localhost'].includes(location.hostname)) return {}
  const key = 'reroute.slack.tab'
  const id = sessionStorage.getItem(key) || crypto.randomUUID().replaceAll('-', '')
  sessionStorage.setItem(key, id)
  return { 'X-Slack-Session': id }
}

/** held: 409(적용 안 됨). 본문 형식이 같아 그대로 쓴다 */
async function send<T>(path: string, init?: RequestInit, ms = 15000, scope = active): Promise<{ held: boolean; body: T }> {
  if (personal && !API_URL) throw new ApiError(503, 'API 주소를 확인해 주세요.')
  const secure = personal && path !== '/openapi.json'
  if (secure && !scope) throw new ApiError(412, '먼저 여행을 열어 주세요.')
  if (secure) {
    const target = new URL(API_URL, globalThis.location?.origin)
    if (target.protocol !== 'https:' && !['localhost', '127.0.0.1', '[::1]'].includes(target.hostname))
      throw new ApiError(503, '개인 여행은 보안 연결이 필요해요.')
  }
  const version = scope?.id ? revisions.get(scope.id) : undefined
  const headers = secure ? await authHeaders(scope!) : {}
  const check: Record<string, string> = secure && init?.method && version !== undefined
    ? { 'X-Trip-Revision': String(version) } : {}
  const res = await fetch(API_URL + path, {
    cache: 'no-store', redirect: 'error',
    ...init, headers: { ...(path === '/gmail/watch' ? init?.headers : {}), ...localTab(), ...headers, ...check,
      'Content-Type': 'application/json' }, signal: AbortSignal.timeout(ms),
  })
  // Gmail 세션은 HttpOnly 쿠키로 같은 출처(/api) 요청에 실린다. 예약·여행 조회가 권한 거부면 연결 표시를 끈다
  const mail = secure && /^\/(bookings|trip)(\?|$)/.test(path)
  if (res.status === 403 && mail && scope?.owner === readSession()?.user.id) forgetGmail()
  if (!res.ok && res.status !== 409) {
    if (secure && scope?.id && path === '/trip' && !init && [404, 410].includes(res.status)) {
      forget(scope)
      if (scope.id === active?.id) {
        sessionStorage.removeItem(customKey)
        active = undefined
      }
    }
    const detail = await res.json().then((b) => b.detail ?? b.error, () => null)
    throw new ApiError(res.status, typeof detail === 'string' ? detail : `${path}: ${res.status}`)
  }
  const body = await res.json()
  if (secure && readSession()?.user.id !== scope?.owner) throw new ApiError(412, '계정이 변경됐어요.')
  if (path === '/trip' && mail && body.gmail_monitor?.error === 'reconnect') forgetGmail()
  const revision = res.headers?.get?.('X-Trip-Revision')
  const id = body.instance_id ?? body.trip?.instance_id ?? scope?.id
  if (secure && id && path !== '/trip/locations' && path !== '/places/search' && revision != null && (init?.method || path === '/trip')) {
    revisions.set(id, Number(revision))
  }
  return { held: res.status === 409, body: body as T }
}
const call = async <T,>(path: string, init?: RequestInit, ms?: number) => (await send<T>(path, init, ms)).body
export async function enableGmailWatch(owner: string, trip: string, refresh: string) {
  if (!personal || active?.owner !== owner || active.id !== trip || active.scenario !== 'custom')
    throw new Error('여행이 바뀌어 자동 감지를 시작하지 않았어요.')
  const status = await call<GmailWatch>('/gmail/watch', { method: 'POST', headers: {
    'X-Gmail-Refresh': refresh, 'X-Gmail-Consent': 'flight-watch-v1',
  } }, 30000)
  if (status.status !== 'active') throw new Error('자동 감지를 시작하지 못했어요.')
}

export async function gmailWatch(id: string, stop = false) {
  const current = active
  if (!personal || !current || current.id !== id) throw new Error('여행이 바뀌었어요.')
  const status = await call<GmailWatch>('/gmail/watch', stop ? { method: 'DELETE' } : undefined)
  if (current.id !== active?.id || current.owner !== active.owner) throw new Error('여행이 바뀌었어요.')
  return status
}

const postBody = (body: object): RequestInit => ({ method: 'POST', body: JSON.stringify(body) })

// 단일 여행 모드에서 연결한 탭만 살아 있음을 알린다. Slack 메시지는 읽지 않는다.
export function keepSlackTab() {
  if (personal || API_URL !== '/api') return
  const timer = window.setInterval(() => {
    if (sessionStorage.getItem('reroute.slack.connected')) {
      void call<{ connected: boolean }>('/slack/heartbeat', postBody({})).then(({ connected }) => {
        if (!connected) sessionStorage.removeItem('reroute.slack.connected')
      }).catch(() => { /* 서버가 응답을 받지 못하면 자동 만료 */ })
    }
  }, 30000)
  return () => window.clearInterval(timer)
}

/** 여행을 연 계정과 동일한 범위에서만 예약 확인 기록을 읽는다. */
function bookingScope(legacyId?: string) {
  if (!legacyId) return active
  if (!personal || !active) throw new ApiError(412, '먼저 계정을 연결해 주세요.')
  return { owner: active.owner, scenario: 'custom', id: legacyId }
}

// Gmail에서 후보 메일을 한 통씩 확인하므로 조회와 생성 모두 최대 60초를 기다린다.
export async function getBookings(legacyId?: string) {
  if (personal && !active) await getTrip()
  const scope = active
  // 고른 여행 기간의 예약만 '확실'로. 예전 여행을 다시 고를 때는 그 여행의 기간을 모르니 보내지 않는다
  const path = `/bookings${legacyId ? '' : periodQuery()}`
  const { body: data } = await send<BookingRecord & { picked?: string[] }>(path, undefined, 60000, bookingScope(legacyId))
  if (personal && (active?.owner !== scope?.owner || active?.id !== scope?.id)) {
    throw new ApiError(412, '여행이 바뀌었어요. 예약 목록을 다시 열어 주세요.')
  }
  return data
}

/** 늦게 온 응답이 지금 열린 여행의 것인지. 계정 없는 로컬 여행은 번호가 없다 */
export const isOpenTrip = (trip: { instance_id?: string }) => !trip.instance_id || trip.instance_id === active?.id

/** 고른 예약 카드로 새 여행(#166). selected: 카드 ID → 고친 값 */
export async function createTrip(selected: Record<string, Record<string, string>>, legacyId?: string): Promise<OnboardingTrip> {
  if (!API_URL) throw new Error('여행 생성 서버가 연결되지 않았어요.')
  const scope = active
  const period = legacyId ? null : loadPeriod() // 예약 목록을 읽을 때와 같은 기간이어야 같은 카드가 나온다
  const { body: trip } = await send<OnboardingTrip>('/trip', postBody({ selected, ...period }), 60000, bookingScope(legacyId))
  if (personal) {
    if (!scope || scope !== active || !trip.instance_id || trip.scenario_id !== 'custom') {
      throw new ApiError(412, '새 여행 정보를 다시 확인해 주세요.')
    }
    ++lastOpen
    active = { owner: scope.owner, scenario: 'custom', id: trip.instance_id }
    sessionStorage.setItem(customKey, JSON.stringify(active))
  }
  return trip
}

/** 서버가 깨어 있는지. 무료 요금제는 잠들어 있으면 첫 요청이 수십 초 걸린다 */
export async function ping(ms = 5000): Promise<boolean> {
  if (!API_URL) return false
  try {
    await call('/openapi.json', undefined, ms)
    return true
  } catch {
    return false
  }
}

function request(event: TripEvent): [string, object] {
  if (event.type === 'user_approved') return ['/approve', { proposal_id: event.proposal_ref }]
  if (event.type === 'user_rejected') {
    return ['/reject', { proposal_id: event.proposal_ref, reason: event.reason, chosen_instead: event.chosen_instead }]
  }
  throw new Error(`서버에 없는 행동: ${event.type}`)
}

/** 승인·거절을 서버가 실제로 처리하게 한다. 화면이 보고 있는 기록과 서버 상태가 같을 때만(아니면 throw → 기록 재생).
 *  돌려준 기록은 pos 단계만 서버 응답으로 바꾸고, 그 뒤 소식은 기록 그대로다. */
export async function processOnServer(run: Run, pos: number, event: TripEvent): Promise<Run> {
  if (!API_URL) throw new Error('서버 주소 없음')
  if (run.entry.id !== run.record.scenario_id) throw new Error('예산·옵션을 바꾼 기록은 서버에 같은 시나리오가 없음')
  const [path, payload] = request(event)
  const start = await resetTrip(run.record.scenario_id)
  const decisionOf = (id: string) => run.log.find((l) => l.event_id === id)?.decision
  const same = start.steps.length === pos
    && start.steps.every((s, i) => s.after_event === run.record.steps[i].after_event && s.decision === decisionOf(s.after_event))
  if (!same) throw new Error('서버 상태가 화면 기록과 다름')

  const { trip } = await call<{ trip: ServerTrip }>(path, postBody(payload))
  const s = trip.steps.at(-1)!
  const recordedId = run.record.steps[pos]?.after_event
  const steps = [...run.record.steps]
  steps[pos] = toStep(trip, s, event)
  return { ...run, record: { ...run.record, steps }, log: [...run.log.filter((l) => l.event_id !== recordedId), toLog(run, trip, s, recordedId, event.proposal_ref)] }
}

// ---- 서버 응답 → 기록 형식 ----
const toStep = (trip: ServerTrip, s: ServerStep, event: TripEvent): Step => ({
  after_event: s.after_event, event: { ...event, event_id: s.after_event }, shown: s.shown, personalized: s.personalized,
  proposals: trip.proposals, items: trip.items, notified: trip.notified, delay_impact: trip.delay_impact,
})

const toLog = (run: Run, trip: ServerTrip, s: ServerStep, recordedId?: string, proposalRef?: string): RunLogLine => ({
  scenario_id: trip.scenario_id, at_risk: s.shown.impact?.at_risk ?? [], tool_calls: [], citations: [], ...run.log.find((l) => l.event_id === recordedId),
  event_id: s.after_event, mode: trip.mode, decision: s.decision, reason: s.reason,
  proposal_status: (trip.proposals.find((p) => p.proposal_id === proposalRef) ?? trip.proposals.at(-1))?.status ?? null, llm_calls: s.llm_calls, ts: new Date().toISOString(),
})

const USER_TYPE: Partial<Record<ServerStep['decision'], string>> = { apply_approved: 'user_approved', record_rejection: 'user_rejected' }

/** 시연 기록과 서버의 판단이 다른지(서버에 그 판단의 녹화가 없거나 설정이 달라 보류한 경우). 사용자가 바꾼 일정이 있으면 서버가 맞다 */
export const serverDiffers = (run: Run | undefined, trip: ServerTrip) => !!run && !trip.schedule_log.length
  && trip.scenario_id === run.record.scenario_id && trip.steps.some((s, i) => run.record.steps[i]?.after_event === s.after_event
    && run.log.find(l => l.event_id === s.after_event)?.decision !== s.decision)

/** 서버가 기록의 다음 소식까지 미리 처리했는지. 사용자가 한 일이나 바꾼 일정이 있으면 아니다 */
export const serverAhead = (run: Run | undefined, pos: number, trip: ServerTrip) => !!run && pos > 0 && !trip.schedule_log.length
  && trip.scenario_id === run.record.scenario_id && trip.steps.length > pos
  && trip.steps.every((s, i) => run.record.steps[i]?.after_event === s.after_event && (i < pos || run.record.steps[i].event.source !== 'user'))

/** 챗봇이 바꾼 서버 상태를 다른 화면도 보게 기록에 합친다(#111). run은 원래 기록.
 *  서버가 다른 여행이거나 화면(pos)보다 뒤처져 있으면 null: 그때는 다른 화면에 반영하지 않는다. */
export function mergeTrip(run: Run, pos: number, trip: ServerTrip, serverSchedule = false): { run: Run; pos: number } | null {
  // 되돌린 작업은 짝으로 지우고, 항목별로 남은 장소와 시각 변경을 각각 비교한다.
  const edited = new Map<string, ServerTrip['schedule_log']>()
  for (const entry of trip.schedule_log) {
    if (entry.before === entry.after && !entry.before_name) continue // 장소만 정한 것
    const entries = edited.get(entry.item_id) ?? []
    if (entry.undo) entries.pop()
    else entries.push(entry)
    edited.set(entry.item_id, entries)
  }
  const now: ServerTrip = { ...trip, items: trip.items.map((i) => {
    const edits = edited.get(i.id)
    if (!edits?.length) return i
    const places = edits.filter(e => e.before_name && e.after_name)
    const moved = places.length > 0 && places.at(-1)?.after_name === i.name && places[0].before_name !== i.name
    const first = edits.find(e => e.before && e.after)
    const shifted = first?.before && i.at && Date.parse(first.before) !== Date.parse(i.at)
    const schedule_change = moved && shifted ? '장소·시간 변경' : moved ? '장소 변경' : shifted ? '시간 변경' : undefined
    return { ...i, chat_edited: true, schedule_change }
  }) }
  // 복원한 여행과 녹화 파일 없는 Slack·날씨 여행에 이전 예제의 이벤트를 섞지 않는다.
  const replayed = now.items.some((i) => i.demo_request_id && i.vendor_status !== 'waiting')
  const restored = trip.instance_id && !trip.steps.length && trip.scenario_id === run.entry.id
  if (restored || trip.scenario_id === 'custom' || trip.scenario_id === 'weather-live'
    || (serverSchedule && (trip.instance_id || trip.weather || trip.steps.some(s => s.shown.weather_area)
      || ('slack' in trip && trip.slack)))) {
    // Gmail로 만든 여행: 서버가 처리한 소식(이벤트 요약이 붙은 단계)과 그 뒤 사용자 행동을 그대로 보여 준다.
    // 예약으로 만든 여행은 제안 없이 시작하므로, 처음 상태에는 제안·알림을 비워 둬야 어느 소식이 제안을 냈는지 찾는다
    const served = trip.steps.some((s) => s.event) ? trip.steps : []
    const initial = { items: now.items, proposals: served.length ? [] : trip.proposals, notified: served.length ? [] : trip.notified,
      delay_impact: trip.delay_impact, approved_ride: trip.approved_ride }
    const steps = served.map((s) => toStep(now, s, s.event ?? {
      event_id: s.after_event, source: 'user', source_record_id: s.after_event, type: USER_TYPE[s.decision] ?? 'user_answer',
      trip_id: served.find((x) => x.event)?.event?.trip_id ?? '', tz: trip.tz, occurred_at: new Date().toISOString(),
    }))
    if (steps.length) steps[steps.length - 1].approved_ride = trip.approved_ride
    // 예산과 환승 한도는 예제 기록이 아니라 이 여행의 설정을 보여 준다
    const options = trip.options ?? trip.traveler
    const record = { scenario_id: trip.scenario_id, budget: options?.max_extra_cost ?? null, initial, steps }
    const entry = run.entry.options && options ? { ...run.entry, options: { ...run.entry.options, ...options } } : run.entry
    return { run: { ...run, entry, record, log: served.map((s) => toLog(run, trip, s)) }, pos: steps.length }
  }
  if (run.entry.id !== run.record.scenario_id || trip.scenario_id !== run.entry.id) return null
  // 적용되지 않은 사용자 행동(hold)은 바뀐 것이 없어 단계로 세지 않는다. 다시 묻는 질문은 남긴다
  const served = trip.steps.filter((s) => !(s.after_event.startsWith('API-') && s.decision === 'hold' && !s.reason.startsWith('질문:')))
  if (!served.length || served.length < pos) return null

  const steps: Step[] = []
  const log = [...run.log]
  // 녹화 시점의 상태를 유지하되, 제안 ID와 추천은 이 여행에 발급된 값으로 맞춘다.
  const bindProposal = (p: Proposal) => {
    const source = p.source_event_id ?? p.proposal_id.replace(/^PRP-/, '')
    const current = trip.proposals.findLast((q) => q.source_event_id === source)
    return current ? { ...current, status: p.status } : p
  }
  let follows = true // 사용자 행동이 기록과 같으면 그 뒤 소식도 기록으로 이어 갈 수 있다
  let rejected = Math.max(0, trip.preferences_log.length - served.filter((s) => s.decision === 'record_rejection').length)
  for (const [i, s] of served.entries()) {
    const rec = run.record.steps[i]
    const decision = run.log.find((l) => l.event_id === rec?.after_event)?.decision
    if (!s.after_event.startsWith('API-')) {
      if (rec?.after_event !== s.after_event || (!trip.instance_id && !s.personalized && decision !== s.decision)) return null
      // 추천 이유는 녹화에 없어 서버 화면 값을 써야 보인다
      if (trip.instance_id || s.personalized || s.shown.why) {
        const proposals = rec.proposals.map(bindProposal)
        const previous = log.findIndex((row) => row.event_id === s.after_event)
        if (previous >= 0) log[previous] = { ...log[previous], reason: s.reason, decision: s.decision, llm_calls: s.llm_calls }
        steps.push({ ...rec, shown: s.shown, proposals, personalized: s.personalized })
        // 추천이 사라진 뒤에는 녹화된 승인·회신을 이어서 보여 주지 않는다.
        if (s.personalized && decision !== s.decision) follows = false
      } else steps.push(rec)
      continue
    }
    const type = USER_TYPE[s.decision] ?? 'user_answer'
    const rejection = type === 'user_rejected' ? trip.preferences_log[rejected++] : undefined
    const same = rec?.event.type === type && decision === s.decision
      && (!rejection || (rec.event.chosen_instead ?? null) === rejection.chosen)
    follows &&= same
    steps.push(toStep(now, s, {
      event_id: s.after_event, source: 'user', source_record_id: s.after_event, type, trip_id: run.record.steps[0].event.trip_id,
      tz: trip.tz, occurred_at: new Date().toISOString(), reason: rejection?.reason, chosen_instead: rejection?.chosen,
    }))
    log.push(toLog(run, trip, s, same ? rec.after_event : undefined))
  }
  steps.push({ ...steps.pop()!, proposals: now.proposals, items: now.items, notified: now.notified,
    delay_impact: now.delay_impact, approved_ride: now.approved_ride })
  // 뒤 소식의 기록에는 챗봇이 바꾼 일정이 없어 그 일정만 덮어쓴다
  const mine = now.items.filter((i) => i.chat_edited)
  const rest = follows && !replayed ? run.record.steps.slice(served.length) : []
  const upcoming = rest.map((s) => {
    if (!trip.instance_id) {
      const proposals = s.proposals.map((p) => ({ ...p, alternative_id:
        now.proposals.find((q) => q.proposal_id === p.proposal_id)?.alternative_id ?? p.alternative_id }))
      return { ...s, proposals }
    }
    return { ...s, proposals: s.proposals.map(bindProposal) }
  })
  steps.push(...upcoming.map((s) => ({ ...s, items: [...s.items.map((i) => mine.find((m) => m.id === i.id) ?? i), ...mine.filter((m) => !s.items.some((i) => i.id === m.id))] })))
  const entry = trip.options && run.entry.options
    ? { ...run.entry, options: { ...run.entry.options, ...trip.options } } : run.entry
  const budget = trip.options?.max_extra_cost ?? served.find((s) => s.personalized)?.personalized?.budget ?? run.record.budget
  return { run: { ...run, entry, record: { ...run.record, steps, budget }, log }, pos: served.length }
}

// ---- 여행 상태와 챗봇(#33·#111) ----
export interface SlackNotice {
  card?: { card_id: string; impact: string; type?: 'vendor_request' }
  blocked?: string
  resolution?: 'applied' | 'declined' | 'simulated'
  title: string
  change: 'new' | 'changed' | 'cancelled' | 'none'
  phase: 'confirmed' | 'proposed' | 'clue' | 'inferred' | 'withdrawn' | 'conflict'
  label: string
  summary: string
  evidence: string
  place: string
  /** 결정이 필요할 때 루티가 묻는 말. options가 있으면 사용자가 고른다(고른 값도 확인 카드를 거친다) */
  question?: string
  options?: { choice_id: string; label: string }[]
}

export interface SlackStatus {
  can_remember?: boolean
  remembered?: boolean
  checkpoint_failed?: boolean
  recovery_error?: boolean
  asked?: number  // 루티 채팅에 올린 확인 질문 수
  connected?: boolean
  events_enabled?: boolean
  last_push?: string | null
  notices?: SlackNotice[]
  phase: 'stopped' | 'ready' | 'running' | 'error' | 'replay'
  channel: string | null
  channel_id: string | null
  live: boolean
  active: boolean
  last_ok: string | null
  ticket: string | null
  error: string | null
  received: number
  history_count?: number
  range_label?: string | null
  /** 처음 켜고 지난 대화를 읽는 동안만. total이 0이면 아직 몇 개인지 모른다 */
  reading?: { done: number; total: number } | null
  tally?: { skipped: number; ignored: number; found: number; planned?: number; other: number }
  /** 여행 기간이 없는 여행에서 Slack 대화로 모은 기획 기록(원문 없음) */
  plans?: SlackPlan[]
  today?: string
  timezone?: string
}
export type SlackPlan = { summary: string; who: string | null; at: string; agreed: string[]; objected: string[]; guide?: string }
export type SlackAction = 'select' | 'start' | 'stop' | 'status' | 'disconnect' | 'answer'
export type SlackGroup = { id: string; name: string }
export const beginSlack = () => call<{ url: string }>('/slack/oauth/start', postBody({}))
export const finishSlack = (state: string, code: string) =>
  call<{ connected: boolean }>('/slack/oauth/finish', postBody({ state, code })).then(result => {
    if (!personal && API_URL === '/api' && result.connected) sessionStorage.setItem('reroute.slack.connected', '1')
    return result
  })
export const getSlackGroups = () => call<SlackGroup[]>('/slack/groups', postBody({}), 30000)
export const getSlackWatch = () => call<SlackStatus>('/slack/watch')
export const controlSlack = (action: SlackAction, value = '', lookback?: string, consent?: boolean, remember?: boolean) =>
  chat('/slack/watch', { action, value, consent, lookback: action === 'start' ? lookback : undefined,
    remember: action === 'start' && consent && remember ? true : undefined })

export interface OnboardingTrip extends ServerTrip {
  traveler: Traveler; onboarded: boolean; slack?: SlackStatus
  shared?: Traveler; shared_revision?: number; overrides?: string[]
}
export interface TripSummary { needs_reselection?: boolean; id: string; label: string | null; scenario_id: string; finished_at: string | null }

/** 계정이 바뀐 탭은 이전 여행과 승인 요청을 재사용하지 않는다. */
export function clearAccountTab() {
  active = undefined
  lastOpen++
  opening.clear()
  revisions.clear()
  for (const name of [customKey, 'reroute.slack.tab', 'reroute.slack.connected']) sessionStorage.removeItem(name)
}

/** 새 기기에서는 /reset으로 빈 여행을 만들기 전에 본인의 최신 진행 중 여행을 찾는다. */
export async function resumeAccount() {
  const user = readSession()?.user
  if (active && active.owner !== user?.id) clearAccountTab()
  if (!user || active?.id) return
  const { body } = await send<TripSummary[]>('/trips', undefined, 30000, { owner: user.id, scenario: 'S1' })
  const current = body.find(t => !t.finished_at && !t.needs_reselection)
  if (!current) return
  active = { owner: user.id, id: current.id, scenario: current.scenario_id }
  sessionStorage.setItem(customKey, JSON.stringify(active))
  if (current.scenario_id !== 'custom') remember(active, current.id)
}

export const listTrips = () => call<TripSummary[]>('/trips')
export const clearChat = () => call<OnboardingTrip>('/chat', { method: 'DELETE' })
export const finishTrip = () => call('/trip/finish', postBody({})).then(() => getTrip())
/** 여행을 목록에서 바로 뺀다. 보고 있던 여행이면 남은 진행 중 여행(없으면 예제)을 열어 돌려준다 */
export async function deleteTrip(target: TripSummary): Promise<OnboardingTrip | null> {
  if (!personal || !active) throw new ApiError(412, '먼저 계정을 연결해 주세요.')
  const gone = { owner: active.owner, scenario: target.scenario_id, id: target.id }
  revisions.delete(gone.id) // 다른 화면에서 내용이 바뀌었어도 지우겠다는 뜻은 같다
  await send('/trip', { method: 'DELETE' }, 30000, gone)
  forget(gone)
  if (active?.id !== gone.id) return null
  active = undefined
  sessionStorage.removeItem(customKey)
  try {
    await resumeAccount()
    return await getTrip()
  } catch {
    throw new Error('여행은 삭제했어요. 화면을 새로고침해 주세요.')
  }
}
export const saveCommon = (options: Traveler, revision: number) =>
  call('/preferences', postBody({ options, revision })).then(() => getTrip())

/** 30일이 지난 여행을 다시 열면 선택만 해제한다. 다른 여행에 자동으로 쓰지 않는다.
 *  이름(문자열)이면 새 여행을 만든다. period: 새 여행의 기간, 아직 안 정했으면 없다 */
export async function chooseTrip(target: TripSummary | string, period?: TripPeriod) {
  const prior = active
  if (!personal || !prior) throw new ApiError(412, '먼저 계정을 연결해 주세요.')
  const scope = typeof target === 'string' ? { owner: prior.owner, scenario: 'custom' }
    : { owner: prior.owner, scenario: target.scenario_id, id: target.id }
  const seq = ++lastOpen
  const { body } = typeof target === 'string'
    ? await send<OnboardingTrip>('/trips', postBody({ title: target, ...period }), 30000, scope)
    : await send<OnboardingTrip>('/trip', undefined, 30000, scope)
  if (seq !== lastOpen || !body.instance_id || (scope.id && scope.id !== body.instance_id) || scope.scenario !== body.scenario_id) {
    throw new ApiError(412, '여행이 바뀌었어요. 다시 선택해 주세요.')
  }
  active = { ...scope, id: body.instance_id }
  sessionStorage.setItem(customKey, JSON.stringify(active))
  if (typeof target === 'string') { if (period) savePeriod(period); else clearPeriod() } // 지난 여행의 기간으로 예약을 찾지 않는다
  return body
}

export const readWeather = () => call<WeatherPanelStatus>('/weather/watch')
export type WeatherAnswer = 'start' | 'outdoor' | 'indoor'
export const watchWeather = (action: WeatherAnswer, item_id: string, area: string, trip_key: string) =>
  call<WeatherPanelStatus>('/weather/watch', postBody({ action, item_id, area, trip_key }))
export type WeatherAsk = 'initial' | 'retry' | 'dismiss'
/** 추천 계산은 20~40초 걸릴 수 있어 60초를 기다린다. 409 본문에는 상태가 없어 오류로 알린다 */
export async function recommendWeather(body: { trip_key: string; item_id: string; key: string; action: WeatherAsk; feedback?: string; card_id?: string }) {
  const res = await send<WeatherPanelStatus & { detail?: string }>('/weather/recommend', postBody(body), 60000)
  if (res.held) throw new ApiError(409, res.body.detail ?? '추천을 처리하지 못했어요.')
  return res.body
}

let lastOpen = 0
const opening = new Map<string, Promise<OnboardingTrip>>()

async function loadTrip(scenario: string, reset: boolean): Promise<OnboardingTrip> {
  const seq = ++lastOpen
  const open = (scope: Scope) => fetchTrip(scope, reset, seq)
  if (scenario === active?.scenario && active.id) return open(active)
  // 기기에 적어 둔 예제 여행이 다른 기기에서 지워졌거나 만료됐으면 새 예제를 연다
  return withTripScope(scenario, (scope) => open(scope).catch((e) => {
    if (!scope.id || seq !== lastOpen || !(e instanceof ApiError) || ![404, 410].includes(e.status)) throw e
    return open({ ...scope, id: undefined })
  }))
}

async function fetchTrip(scope: Scope, reset: boolean, seq: number): Promise<OnboardingTrip> {
  const { scenario } = scope
  const create = reset || !scope.id
  const previous = active?.scenario === 'custom' && active.owner === scope.owner && scenario !== 'custom'
    ? active.id : undefined
  const { body } = await send<OnboardingTrip>(create ? '/reset' : '/trip',
    create ? postBody({ scenario_id: scenario, previous_trip_id: previous }) : undefined, 60000, scope)
  if (!body.instance_id || (scope.id && body.instance_id !== scope.id) || body.scenario_id !== scenario) {
    throw new ApiError(412, '여행 정보를 다시 확인해 주세요.')
  }
  // 화면을 바꿨더라도 이미 생성한 여행은 다음 탭이 찾을 수 있어야 한다.
  if (scenario !== 'custom' && !scope.id) remember(scope, body.instance_id)
  if (seq !== lastOpen) throw new ApiError(412, '다른 여행으로 이동했어요.')
  if (scenario !== 'custom' && scope.id !== active?.id) {
    if (typeof sessionStorage !== 'undefined') sessionStorage.removeItem(customKey)
  }
  active = { ...scope, id: body.instance_id }
  return body
}

function openTrip(scenario: string, reset: boolean) {
  const key = scenario + (reset ? ':reset' : ':open')
  if (!opening.has(key)) opening.set(key, loadTrip(scenario, reset).finally(() => opening.delete(key)))
  return opening.get(key)!
}

export const getTrip = (scenario = active?.scenario ?? 'S1') =>
  personal ? openTrip(scenario, false) : call<OnboardingTrip>('/trip', undefined, 60000)
export const resetTrip = (scenario_id: string) =>
  personal ? openTrip(scenario_id, true) : call<OnboardingTrip>('/reset', postBody({ scenario_id }), 60000)
export const saveOptions = (options: Traveler) => call<OnboardingTrip>('/options', postBody(options))
export const clearMemory = () => call<OnboardingTrip>('/memory', { method: 'DELETE' })

/** 화면의 승인·거절을 서버의 지금 상태에 그대로 적용한다(초기화하지 않음: 챗봇이 바꾼 내용과 대화를 지킨다) */
export async function actOnServer(event: TripEvent): Promise<ServerTrip> {
  const [path, payload] = request(event)
  return (await call<{ trip: ServerTrip }>(path, postBody(payload))).trip
}

export const setOption = async (name: OptionName, value: unknown) =>
  (await call<{ traveler: Traveler }>('/options', postBody({ name, value }))).traveler
export const finishOnboarding = (options?: Traveler) => call<OnboardingTrip>('/onboarding/done', postBody({ options }))
export const followCommon = (name: string) => call<OnboardingTrip>('/options/' + name, { method: 'DELETE' })
/** 직접 추가(#167). at은 여행지 시각(2027-05-25T10:00) */
/** near는 추천받을 때 쓴 지역, query는 직접 찾은 장소를 찾은 말, category는 고른 종류 */
export const addItem = (name: string, at: string, more: { place_id?: string; near?: string; query?: string; category?: PlaceCategory } = {}) =>
  call<{ message: string; trip: OnboardingTrip }>('/items', postBody({ name, at, ...more }))
/** 직접 찾은 장소. query는 이 곳을 찾은 말로, 여행 기록에는 장소 ID와 이 말만 남는다 */
export interface Spot { id: string; name: string; address: string; query: string }
/** 이름이나 주소로 장소 찾기. 여행 지역에서 먼저 찾고 없으면 전국에서 찾는다. area는 찾은 지역(전국이면 빈 글자) */
export async function searchPlaces(query: string, nationwide = false) {
  const res = await call<{ places: Omit<Spot, 'query'>[]; query: string; area: string }>('/places/search', postBody({ query, nationwide }))
  return { area: res.area, places: res.places.map((p): Spot => ({ ...p, query: res.query })) }
}
/** 장소 없이 넣은 일정에 장소를 정한다 */
export const setItemPlace = (id: string, spot: Spot) =>
  call<{ message: string; trip: OnboardingTrip }>(`/items/${encodeURIComponent(id)}/place`, postBody({ place_id: spot.id, query: spot.query }))
/** 장소 추천(#297). at은 YYYY-MM-DDTHH:MM, 종류를 안 고르면 category 없이. near는 직접 쓴 지역 */
export const getPlaceRecommendations = (at: string, category?: PlaceCategory, near?: string) =>
  call<PlaceRecommendations>('/places/recommendations?' + new URLSearchParams({ at, ...(category && { category }), ...(near && { near }) }))

export type MapChoice = { label: string; point: { latitude: number; longitude: number } }
export type MapLocationsResult = Record<string, { choices?: MapChoice[]; automatic?: boolean; maps_query?: string }>

export async function locateItems(tripId: string, ids: string[]) {
  const scope = active
  if (!personal || scope?.scenario !== 'custom' || scope.id !== tripId)
    throw new ApiError(412, '지도에 표시할 여행을 다시 확인해 주세요.')
  const { body } = await send<{ locations: MapLocationsResult }>('/trip/locations', postBody({ item_ids: ids }), 60000, scope)
  if (active?.id !== tripId) throw new ApiError(412, '여행이 바뀌었어요.')
  return body.locations
}

/** 내 일정 지도: 이어진 장소 사이 도로 경로. 길을 못 찾은 구간은 null */
export interface RoadLeg { minutes: number; meters?: number }
export const roadPaths = (points: [number, number][]) =>
  call<{ paths: ([number, number][] | null)[]; legs?: (RoadLeg | null)[] }>('/trip/paths', postBody({ points }))

export const deleteItem = (id: string) => call<{ message: string; trip: OnboardingTrip }>(`/items/${encodeURIComponent(id)}`, { method: 'DELETE' })

export interface ChatResult { reply: string; trip: OnboardingTrip; held: boolean }
export async function reviewChanges(trip: OnboardingTrip, action: 'review' | 'dismiss') {
  const scope = active
  if (!trip.response_review || (personal && scope?.id !== trip.instance_id))
    throw new ApiError(412, '최신 여행을 다시 확인해 주세요.')
  const { body } = await send<OnboardingTrip>('/trip/response',
    postBody({ key: trip.response_review.key, action, consent: action === 'review' }), 50000, scope)
  if (active?.owner !== scope?.owner || active?.id !== scope?.id || body.instance_id !== trip.instance_id)
    throw new ApiError(412, '여행이 바뀌었어요.')
  return body
}
/** 409(바뀌지 않음)도 이유가 reply에 담겨 온다. held로 구분한다 */
async function chat(path: string, body: object): Promise<ChatResult> {
  const res = await send<Omit<ChatResult, 'held'>>(path, postBody(body))
  return { ...res.body, held: res.held }
}
export const sendChat = (text: string, request_id?: string, tripId?: string, pick?: { card_id: string; choice: number }) => {
  if (personal && tripId !== active?.id) throw new ApiError(412, '여행을 다시 확인해 주세요.')
  return chat('/chat', { text, request_id, ...pick })
}
export type DemoOutcome = 'confirmed' | 'declined' | 'timeout'
export const replayReply = (request_id: string, outcome: DemoOutcome) => chat('/chat/demo-reply', { request_id, outcome })
/** 등록 안 된 발신자의 항공편 메일에 대한 답. after는 항공사 앱에서 본 도착 시각(YYYY-MM-DDTHH:MM) */
export const answerFlight = (id: string, answer: 'yes' | 'no', after?: string) =>
  chat('/gmail/flight-check', { id, answer, ...(after && { after }) })
export const confirmCard = (card_id: string, ok: boolean) => chat('/chat/confirm', { card_id, ok })
