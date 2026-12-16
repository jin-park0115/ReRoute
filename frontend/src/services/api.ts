// 서버(#110, Render #125) 연결. 주소는 빌드 환경변수 VITE_API_URL로 받는다. 없거나 꺼져 있으면 화면은 기록 재생만 한다.
// 시연 암호(X-Demo-Key)는 화면 코드에 넣지 않는다: 화면에서 부르는 서버는 항상 녹화 재생(cached)이다.
import type { OptionName, Traveler } from './onboarding'
import type { Proposal, Run, RunLogLine, ServerStep, ServerTrip, Snapshot, Step, TripEvent } from '../types/records'

export const API_URL = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')

/** 서버가 거절한 요청. message는 서버가 준 이유(detail) */
export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}

/** held: 409(적용 안 됨). 본문 형식이 같아 그대로 쓴다 */
async function send<T>(path: string, init?: RequestInit, ms = 15000): Promise<{ held: boolean; body: T }> {
  const res = await fetch(API_URL + path, {
    ...init, headers: { 'Content-Type': 'application/json' }, signal: AbortSignal.timeout(ms),
  })
  if (!res.ok && res.status !== 409) {
    const detail = await res.json().then((b) => b.detail ?? b.error, () => null)
    throw new ApiError(res.status, typeof detail === 'string' ? detail : `${path}: ${res.status}`)
  }
  return { held: res.status === 409, body: (await res.json()) as T }
}
const call = async <T,>(path: string, init?: RequestInit, ms?: number) => (await send<T>(path, init, ms)).body
const postBody = (body: object): RequestInit => ({ method: 'POST', body: JSON.stringify(body) })

/** 고른 예약 카드로 새 여행(#166). selected: 카드 ID → 고친 값 */
export async function createTrip(selected: Record<string, Record<string, string>>): Promise<Snapshot & { tz: string }> {
  if (!API_URL) throw new Error('여행 생성 서버가 연결되지 않았어요.')
  return call<Snapshot & { tz: string }>('/trip', postBody({ selected }))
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
  after_event: s.after_event, event: { ...event, event_id: s.after_event }, shown: s.shown,
  proposals: trip.proposals, items: trip.items, notified: trip.notified,
})

const toLog = (run: Run, trip: ServerTrip, s: ServerStep, recordedId?: string, proposalRef?: string): RunLogLine => ({
  scenario_id: trip.scenario_id, at_risk: [], tool_calls: [], citations: [], ...run.log.find((l) => l.event_id === recordedId),
  event_id: s.after_event, mode: trip.mode, decision: s.decision, reason: s.reason,
  proposal_status: (trip.proposals.find((p) => p.proposal_id === proposalRef) ?? trip.proposals.at(-1))?.status ?? null, llm_calls: s.llm_calls, ts: new Date().toISOString(),
})

const USER_TYPE: Partial<Record<ServerStep['decision'], string>> = { apply_approved: 'user_approved', record_rejection: 'user_rejected' }

/** 챗봇이 바꾼 서버 상태를 다른 화면도 보게 기록에 합친다(#111). run은 원래 기록.
 *  서버가 다른 여행이거나 화면(pos)보다 뒤처져 있으면 null: 그때는 다른 화면에 반영하지 않는다. */
export function mergeTrip(run: Run, pos: number, trip: ServerTrip): { run: Run; pos: number } | null {
  if (run.entry.id !== run.record.scenario_id || trip.scenario_id !== run.entry.id) return null
  const edited = new Set(trip.schedule_log.map((l) => l.item_id))
  const now: ServerTrip = { ...trip, items: trip.items.map((i) => (edited.has(i.id) ? { ...i, chat_edited: true } : i)) }
  // 적용되지 않은 사용자 행동(hold)은 바뀐 것이 없어 단계로 세지 않는다. 다시 묻는 질문은 남긴다
  const served = trip.steps.filter((s) => !(s.after_event.startsWith('API-') && s.decision === 'hold' && !s.reason.startsWith('질문:')))
  if (!served.length || served.length < pos) return null

  const steps: Step[] = []
  const log = [...run.log]
  let follows = true // 사용자 행동이 기록과 같으면 그 뒤 소식도 기록으로 이어 갈 수 있다
  let rejected = 0
  for (const [i, s] of served.entries()) {
    const rec = run.record.steps[i]
    const decision = run.log.find((l) => l.event_id === rec?.after_event)?.decision
    if (!s.after_event.startsWith('API-')) {
      if (rec?.after_event !== s.after_event || decision !== s.decision) return null
      steps.push(s.personalized ? { ...rec, shown: s.shown, personalized: s.personalized } : rec)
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
  steps.push({ ...steps.pop()!, proposals: now.proposals, items: now.items, notified: now.notified })
  // 뒤 소식의 기록에는 챗봇이 바꾼 일정이 없어 그 일정만 덮어쓴다
  const mine = now.items.filter((i) => i.chat_edited)
  const rest = follows ? run.record.steps.slice(served.length) : []
  // 취향으로 추천이 바뀌었으면 뒤 소식의 기록에도 바뀐 추천을 남긴다
  const choice = (p: Proposal) => ({ ...p, alternative_id: now.proposals.find((q) => q.proposal_id === p.proposal_id)?.alternative_id ?? p.alternative_id })
  steps.push(...rest.map((s) => ({ ...s, proposals: s.proposals.map(choice), items: [...s.items.map((i) => mine.find((m) => m.id === i.id) ?? i), ...mine.filter((m) => !s.items.some((i) => i.id === m.id))] })))
  const taste = served.find((s) => s.personalized)?.personalized
  return { run: { ...run, record: { ...run.record, steps, ...(taste && { budget: taste.budget }) }, log }, pos: served.length }
}

// ---- 여행 상태와 챗봇(#33·#111) ----
/** 설문(#167)이 쓰는 값이 붙은 여행 상태 */
export interface OnboardingTrip extends ServerTrip { traveler: Traveler; onboarded: boolean }
export const getTrip = () => call<OnboardingTrip>('/trip', undefined, 60000) // 잠든 서버를 깨우는 첫 요청일 수 있다
export const resetTrip = (scenario_id: string) => call<OnboardingTrip>('/reset', postBody({ scenario_id }), 60000)

/** 화면의 승인·거절을 서버의 지금 상태에 그대로 적용한다(초기화하지 않음: 챗봇이 바꾼 내용과 대화를 지킨다) */
export async function actOnServer(event: TripEvent): Promise<ServerTrip> {
  const [path, payload] = request(event)
  return (await call<{ trip: ServerTrip }>(path, postBody(payload))).trip
}

export const setOption = async (name: OptionName, value: unknown) =>
  (await call<{ traveler: Traveler }>('/options', postBody({ name, value }))).traveler
export const finishOnboarding = () => call<OnboardingTrip>('/onboarding/done', postBody({}))
/** 직접 추가(#167). at은 여행지 시각(2027-05-25T10:00) */
export const addItem = (name: string, at: string) => call<{ message: string; trip: OnboardingTrip }>('/items', postBody({ name, at }))

export const deleteItem = (id: string) => call<{ message: string; trip: OnboardingTrip }>(`/items/${encodeURIComponent(id)}`, { method: 'DELETE' })

export interface ChatResult { reply: string; trip: OnboardingTrip; held: boolean }
/** 409(바뀌지 않음)도 이유가 reply에 담겨 온다. held로 구분한다 */
async function chat(path: string, body: object): Promise<ChatResult> {
  const res = await send<Omit<ChatResult, 'held'>>(path, postBody(body))
  return { ...res.body, held: res.held }
}
export const sendChat = (text: string) => chat('/chat', { text })
export const confirmCard = (card_id: string, ok: boolean) => chat('/chat/confirm', { card_id, ok })
