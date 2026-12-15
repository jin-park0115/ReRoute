// 서버(#110, Render #125) 연결. 주소는 빌드 환경변수 VITE_API_URL로 받는다. 없거나 꺼져 있으면 화면은 기록 재생만 한다.
// 시연 암호(X-Demo-Key)는 화면 코드에 넣지 않는다: 화면에서 부르는 서버는 항상 녹화 재생(cached)이다.
import type { Run, RunLogLine, Snapshot, Step, TripEvent } from '../types/records'

export const API_URL = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')

/** reroute/api.py _trip(): 지금 상태와 처리한 이벤트들 */
interface ServerStep { after_event: string; decision: RunLogLine['decision']; reason: string; llm_calls: number; shown: Step['shown'] }
interface ServerTrip extends Snapshot { scenario_id: string; mode: RunLogLine['mode']; steps: ServerStep[] }

async function call<T>(path: string, init?: RequestInit, ms = 15000): Promise<T> {
  const res = await fetch(API_URL + path, {
    ...init, headers: { 'Content-Type': 'application/json' }, signal: AbortSignal.timeout(ms),
  })
  // 409는 hold(적용 안 됨): 본문 형식이 같아 그대로 쓴다
  if (!res.ok && res.status !== 409) throw new Error(`${path}: ${res.status}`)
  return (await res.json()) as T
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
  const start = await call<ServerTrip>('/reset', { method: 'POST', body: JSON.stringify({ scenario_id: run.record.scenario_id }) }, 60000)
  const decisionOf = (id: string) => run.log.find((l) => l.event_id === id)?.decision
  const same = start.steps.length === pos
    && start.steps.every((s, i) => s.after_event === run.record.steps[i].after_event && s.decision === decisionOf(s.after_event))
  if (!same) throw new Error('서버 상태가 화면 기록과 다름')

  const { trip } = await call<{ trip: ServerTrip }>(path, { method: 'POST', body: JSON.stringify(payload) })
  const s = trip.steps.at(-1)!
  const step: Step = {
    after_event: s.after_event, event: { ...event, event_id: s.after_event }, shown: s.shown,
    proposals: trip.proposals, items: trip.items, notified: trip.notified,
  }
  const recordedId = run.record.steps[pos]?.after_event
  const recorded = run.log.find((l) => l.event_id === recordedId)
  const log: RunLogLine = {
    scenario_id: trip.scenario_id, at_risk: [], tool_calls: [], citations: [], ...recorded,
    event_id: s.after_event, mode: trip.mode, decision: s.decision, reason: s.reason,
    proposal_status: step.proposals.find((p) => p.proposal_id === event.proposal_ref)?.status ?? step.proposals.at(-1)?.status ?? null,
    llm_calls: s.llm_calls, ts: new Date().toISOString(),
  }
  const steps = [...run.record.steps]
  steps[pos] = step
  return { ...run, record: { ...run.record, steps }, log: [...run.log.filter((l) => l.event_id !== recordedId), log] }
}
