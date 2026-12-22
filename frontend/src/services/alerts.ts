// 홈 화면 알림. 서버 reroute/alerts.py와 같은 규칙으로 기록(steps)에서 만든다: 녹화 재생에도 서버가 없어서.
// 규칙을 바꾸면 둘 다 고친다. 알릴 일이 생기면 열고, 대안을 고르거나(승인·거절) 답하면 닫는다.
import type { Item, Run, Step } from '../types/records'
import { duration, hhmm, minutesBetween, type TripView } from './tripView'

export type AlertKind = 'risk' | 'question' | 'unresolved'
export type AlertTarget = 'alternatives' | 'messages' | 'chat' | 'home'

export interface HomeAlert {
  id: string
  kind: AlertKind
  status: 'open' | 'cleared'
  event_id: string
  proposal_id: string | null
  item_ids: string[]
  item_names: string
  title: string
  detail: string
  cta: AlertTarget
  opened_at: string
  cleared_at: string | null
  cleared_by: string | null
}

const names = (items: Item[], ids: string[]) =>
  items.filter((i) => ids.includes(i.id)).map((i) => (i.type === 'flight' && i.flight) || i.name || i.id).join(', ')

function flightDetail(step: Step, tz: string) {
  const e = step.event
  if (e.type !== 'flight_arrival_changed' || !e.before || !e.after) return ''
  // 바로 앞 소식이 아니라 예약한 도착과 비교한다: 22:30 지연이 20:40으로 줄어도 10:40 예약보다는 늦은 것이다
  const booked = step.items.find((i) => i.type === 'flight' && i.flight === e.flight && i.arrive
    && Math.abs(Date.parse(i.arrive) - Date.parse(e.before!)) < 86_400_000)?.arrive
  const from = booked && Date.parse(booked) !== Date.parse(e.after) ? booked : e.before
  const min = minutesBetween(from, e.after)
  const change = min ? `${duration(min)} ${min > 0 ? '지연' : '당겨짐'}` : '시각 변경'
  return `${e.flight ?? '항공편'} ${change} · 도착 ${hhmm(from, tz)} → ${hhmm(e.after, tz)}`
}

/** pos번째 이벤트까지 처리한 뒤의 알림 기록 전체(닫힌 것 포함), 먼저 연 순서 */
export function deriveAlerts(run: Run, pos: number, tz: string): HomeAlert[] {
  const alerts: HomeAlert[] = []
  const steps = run.record.steps.slice(0, pos)
  steps.forEach((step, k) => {
    const log = run.log.find((l) => l.event_id === step.after_event)
    if (!log) return
    const e = step.event
    const at = e.occurred_at
    const status = (id: string) => step.proposals.find((p) => p.proposal_id === id)?.status
    const clear = (a: HomeAlert, by: string) => Object.assign(a, { status: 'cleared', cleared_at: at, cleared_by: by })
    for (const a of alerts) {
      if (a.status !== 'open') continue
      const now = a.proposal_id ? status(a.proposal_id) : undefined
      if (a.proposal_id && now && now !== 'pending_approval') clear(a, now)
      else if (a.kind === 'question' && e.type === 'user_answer') clear(a, 'answered')
      else if (!a.proposal_id && e.type === 'flight_arrival_changed' && log.decision !== 'silent_duplicate') clear(a, 'superseded')
      else if (a.kind === 'unresolved' && (e.type === 'user_approved' || e.type === 'user_rejected') && log.decision !== 'hold') clear(a, 'chosen')
    }

    const open = (kind: AlertKind, fields: Partial<HomeAlert>) => alerts.push({
      id: `ALR-${alerts.length + 1}`, kind, status: 'open', event_id: e.event_id, proposal_id: null, item_ids: log.at_risk,
      item_names: names(step.items, log.at_risk), title: '', detail: '', cta: 'home', opened_at: at, cleared_at: null, cleared_by: null,
      ...fields,
    })
    // 이 이벤트로 새로 생긴 제안. 기록의 proposal_status는 처리 직후 상태다
    const before = new Set((k ? steps[k - 1] : run.record.initial).proposals.map((p) => p.proposal_id))
    const created = step.proposals.find((p) => !before.has(p.proposal_id))
      ?? step.proposals.find((p) => p.proposal_id === step.shown.proposal_id)
    const n = log.at_risk.length
    if (log.decision === 'intervene' && created && log.proposal_status === 'pending_approval') {
      open('risk', { proposal_id: created.proposal_id, title: `일정 ${n}건을 조정해야 해요`, detail: flightDetail(step, tz) || log.reason, cta: 'alternatives' })
    } else if (log.decision === 'intervene' && n && e.type === 'flight_arrival_changed') {
      open('risk', { title: `일정 ${n}건을 직접 조정해야 해요`, detail: flightDetail(step, tz) || log.reason,
        cta: step.shown.drafts.length ? 'messages' : 'chat' })
    } else if (log.decision === 'intervene' && n && (e.type === 'vendor_reply' || e.type === 'reply_timeout')) {
      open('unresolved', { title: '업체 변경이 확정되지 않았어요', detail: log.reason, cta: 'alternatives' })
    } else if (log.decision === 'hold' && log.reason.startsWith('질문:')) {
      open('question', { item_ids: [], item_names: '', title: '확인할 정보가 하나 있어요', detail: log.reason.slice(3).trim() })
    }
  })
  return alerts
}

/** 캐러셀에 띄울 열린 알림, 최근 것부터 */
export const openAlerts = (alerts: HomeAlert[]) => alerts.filter((a) => a.status === 'open').reverse()

/** 일정 항목의 기준 시각. 항공편은 도착, 렌터카는 픽업, 숙소는 체크인 마감 */
export function itemTime(i: Item): string | undefined {
  if (i.status === 'cancelled') return undefined
  return i.type === 'flight' ? i.arrive : i.type === 'rental' ? i.pickup_at : i.type === 'hotel' ? i.checkin_until : i.at
}

/** 다음 일정 카드의 이름. 항공편은 편명, 렌터카·숙소는 무엇을 하는 시각인지 붙인다 */
export function itemLabel(i: Item): string {
  if (i.type === 'flight') return `${i.flight ?? '항공편'} 도착`
  if (i.type === 'rental') return `${i.name ?? '렌터카'} 픽업`
  if (i.type === 'hotel') return `${i.name ?? '숙소'} 체크인 마감`
  return i.name ?? i.id
}

/** 예약한 도착과 새 도착 사이의 일정 → 그 비행기의 새 도착. 비행기가 아직 안 와서 제시간에 갈 수 없다
 *  (픽업은 마감 전이면 늦게 갈 수도 있다). 업체가 확정한 새 시각이라도 도착 전이면 넣는다 */
export function missedItems(items: Item[], arrivals: TripView['arrivals']): Record<string, string> {
  const flights = items.filter((i) => i.type === 'flight' && i.arrive && arrivals[i.id])
  return Object.fromEntries(items.flatMap((i) => {
    const at = Date.parse(itemTime(i) ?? '')
    const late = i.type !== 'flight' && flights.find((f) => at >= Date.parse(f.arrive!) && at < Date.parse(arrivals[f.id]))
    return late ? [[i.id, arrivals[late.id]]] : []
  }))
}

/** 도착 전에 잡혀 다시 정해야 한다고 표시할 일정. 영향 계산이 보류된 항공사 메일 지연만:
 *  계산했으면 그 결과(픽업 마감 전이면 늦게 가도 됨)를 따른다. 업체에 이미 물어본 픽업은 그 상태를 보여 준다 */
export function needsNewTime(items: Item[], missed: Record<string, string>, checked: boolean, mailArrival?: string): string[] {
  if (checked || !mailArrival) return []
  return items.filter((i) => i.id in missed && !['waiting', 'declined', 'timeout'].includes(i.vendor_status ?? '')).map((i) => i.id)
}

/** now 이후 가장 가까운 일정. 없으면 undefined.
 *  arrivals: 항공편마다 지금 도착 예정(변경 소식 반영). skip: 건너뛸 항목 */
export function nextItem(items: Item[], now: string, arrivals: TripView['arrivals'] = {}, skip: string[] = []): { item: Item; at: string } | undefined {
  return items
    .filter((item) => !skip.includes(item.id))
    .map((item) => ({ item, at: arrivals[item.id] ?? itemTime(item) }))
    .filter((x): x is { item: Item; at: string } => !!x.at && Date.parse(x.at) >= Date.parse(now))
    .sort((a, b) => Date.parse(a.at) - Date.parse(b.at))[0]
}
