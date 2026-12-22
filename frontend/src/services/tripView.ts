// 기록 → 화면 데이터. 판단(위험 여부, 대안 통과, 추천, 상태 전환)은 기록 값을 그대로 쓰고 다시 계산하지 않는다.
// 화면에서 하는 계산은 시각 표시와 두 시각의 차이(지연 몇 분, 여유 몇 분)뿐이다.
import type {
  Alternative, Citation, Draft, Impact, Item, Proposal, RecordIndex, Run, RunLogLine, Snapshot, Step, TripEvent, UserOptions, WeatherAdvice, WeatherPanelStatus,
} from '../types/records'

export type Trip = RecordIndex['trip']
export type Stage = 'normal' | 'question' | 'intervene' | 'approved' | 'rejected' | 'withdrawn'

export interface Offer {
  alternatives: Alternative[]
  drafts: Draft[]
  proposal: Proposal | null // 현재 상태
  recommended: string | null
  citations: Citation[]
  why?: Step['shown']['why']
}

/** 택시 한 대의 마감 위험과 구분해 Python이 기록한 모든 후보의 제외 사유를 확인한다. */
export function allMissCheckin(offer: Offer | null): boolean {
  const options = offer?.alternatives ?? []
  return options.length > 0 && options.every((a) =>
    !a.pass && a.kind !== 'flight' && a.reason.includes('체크인 마감 초과('))
}

export interface Vendor {
  status: NonNullable<Item['vendor_status']>
  card?: string
  deadline?: string
  reply?: { quote: string; at: string }
}

export interface TripView {
  ride?: Snapshot['approved_ride']
  weather?: WeatherAdvice[]
  weatherMissing?: string[]
  tz: string
  budget: number | null
  maxTransfers: number
  stage: Stage
  items: Item[]
  flight?: Item
  arrival?: string // flight의 현재 도착 예정
  arrivals: Record<string, string> // 항공편마다 현재 도착 예정(항목 id 기준). 왕복이면 늦어진 편만 새 시각이다
  arrivalSource?: Citation
  impact: Impact | null
  impactCitations: Citation[]
  openRisks: string[]
  delayImpact?: Snapshot['delay_impact']
  offer: Offer | null
  chosen: Alternative | null // 반영했거나(승인) 고른(거절 후) 대안, 대기 중이면 추천 대안
  rejection: { reason?: string; chosen?: string | null; hasDrafts: boolean } | null
  question: { text: string; field?: string } | null
  vendor: Vendor | null
  last: RunLogLine | null // 직전 이벤트의 판단
  sources: Record<string, { label: string; body?: string }>
}

// ---- 표시 형식 ----
const timeFmt = new Map<string, Intl.DateTimeFormat>()
function fmt(tz: string, kind: 'time' | 'day' | 'date') {
  const key = tz + kind
  if (!timeFmt.has(key)) {
    const opts: Intl.DateTimeFormatOptions =
      kind === 'time' ? { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }
        : kind === 'day' ? { year: 'numeric', month: '2-digit', day: '2-digit' }
          : { month: 'long', day: 'numeric', weekday: 'long' }
    timeFmt.set(key, new Intl.DateTimeFormat(kind === 'time' ? 'en-GB' : kind === 'day' ? 'en-CA' : 'ko-KR', { timeZone: tz, ...opts }))
  }
  return timeFmt.get(key)!
}
export const hhmm = (iso: string, tz: string) => fmt(tz, 'time').format(new Date(iso))
export const dayKey = (iso: string, tz: string) => fmt(tz, 'day').format(new Date(iso))
export function dayLabel(iso: string, tz: string) {
  const parts = fmt(tz, 'date').formatToParts(new Date(iso))
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? ''
  const num = (t: string) => get(t).replace(/\D/g, '') // 환경에 따라 "5월"·"5"로 다르게 나와서 숫자만
  return `${num('month')}월 ${num('day')}일 · ${get('weekday')}`
}
/** 기준일과 같은 날이면 "20:30", 다음 날이면 "내일 09:00" */
export function when(iso: string, tz: string, base: string) {
  const days = Math.round((Date.parse(dayKey(iso, tz)) - Date.parse(dayKey(base, tz))) / 86400000)
  return `${days === 1 ? '내일 ' : days ? `${dayLabel(iso, tz).split(' · ')[0]} ` : ''}${hhmm(iso, tz)}`
}
export const minutesBetween =(from: string, to: string) => Math.round((Date.parse(to) - Date.parse(from)) / 60000)
export function duration(min: number) {
  const h = Math.floor(Math.abs(min) / 60), m = Math.abs(min) % 60
  return [h && `${h}시간`, m && `${m}분`].filter(Boolean).join(' ') || '0분'
}
/** 받침에 맞는 "로/으로" (ㄹ 받침은 "로") */
export function ro(word: string) {
  const c = word.charCodeAt(word.length - 1) - 0xac00
  const jong = c >= 0 && c <= 11171 ? c % 28 : 0
  return `${word}${jong && jong !== 8 ? '으로' : '로'}`
}
export const won =(n: number) => `${n.toLocaleString('ko-KR')}원`

// ---- 재생: 다음 이벤트와 사용자가 할 수 있는 행동 ----
function eventKey(e: TripEvent) {
  const { event_id, ...rest } = e
  void event_id
  return JSON.stringify(rest)
}

/** 같은 예산에서 pos까지 같은 이벤트를 받은 기록이면, 그 다음은 다른 선택의 결과로 이어서 재생할 수 있다 (예: S1 승인 · S5 거절) */
export function samePrefix(a: Run, b: Run, pos: number) {
  if (a.record.budget !== b.record.budget || b.record.steps.length <= pos) return false
  for (let i = 0; i < pos; i++) if (eventKey(a.record.steps[i].event) !== eventKey(b.record.steps[i].event)) return false
  return true
}

export interface UserAction { runId: string; event: TripEvent }

/** 지금 단계에서 기록이 있는 사용자 행동(승인·거절·답변). 현재 기록을 먼저 둔다 */
export function userActions(runs: Record<string, Run>, runId: string, pos: number): UserAction[] {
  const cur = runs[runId]
  if (!cur) return []
  return [cur, ...Object.values(runs).filter((r) => r !== cur && samePrefix(cur, r, pos))]
    .map((r) => ({ runId: r.entry.id, event: r.record.steps[pos]?.event }))
    .filter((a): a is UserAction => a.event?.source === 'user')
}

/** 같은 첫 이벤트를 예산만 바꿔 돌린 기록들 (export_demo.py의 --budget 기록). 예산 비교 화면용 */
export function budgetVariants(runs: Record<string, Run>, runId: string): Run[] {
  const cur = runs[runId]
  const first = cur?.record.steps[0]?.event
  if (!first) return []
  return Object.values(runs).filter((r) => r !== cur && r.record.budget !== cur.record.budget
    && r.record.steps[0] && eventKey(r.record.steps[0].event) === eventKey(first))
}

/** 같은 항공편 변경에서 시작해 옵션만 바꿔 돌린 기록들(현재 기록 포함). 설정 화면(#109)이 미리 보기로 쓴다 */
export function optionVariants(runs: Record<string, Run>, runId: string): Run[] {
  const start = (run?: Run) => {
    const e = run?.record.steps[0]?.event
    return e?.type === 'flight_arrival_changed' ? JSON.stringify([e.trip_id, e.flight, e.before, e.after, e.departure_airport]) : null
  }
  const key = start(runs[runId])
  return key ? Object.values(runs).filter((r) => r.entry.options && start(r) === key) : []
}

/** 옵션이 모두 같은지(꼭 지킬 일정은 순서 무시) */
export function sameOptions(a: UserOptions, b: UserOptions) {
  const norm = (o: UserOptions) => JSON.stringify(Object.entries({ ...o, must_keep: [...o.must_keep].sort() }).sort())
  return norm(a) === norm(b)
}

/** 직접 만든 여행에는 녹화가 없다: 서버가 낸 제안으로 승인 행동을 만든다 */
export function servedApproval(runId: string, run: Run, proposal?: Proposal | null): UserAction[] {
  const last = run.record.steps.at(-1)
  if (!last || proposal?.status !== 'pending_approval') return []
  return [{ runId, event: { event_id: 'SERVED-APPROVE', source: 'user', source_record_id: 'SERVED-APPROVE', type: 'user_approved',
    trip_id: last.event.trip_id, tz: last.event.tz, occurred_at: last.event.occurred_at, proposal_ref: proposal.proposal_id } }]
}

export const nextEvent =(run: Run, pos: number): TripEvent | undefined => run.record.steps[pos]?.event

// ---- 화면 데이터 ----
function findLast<T>(arr: T[], ok: (x: T) => unknown): T | undefined {
  for (let i = arr.length - 1; i >= 0; i--) if (ok(arr[i])) return arr[i]
  return undefined
}

function sourceLabel(e: TripEvent) {
  if (e.source === 'weather') return e.body?.includes('강수·바람') ? '시간별 강수·바람 예보' : '시간별 강수 확률'
  if (e.source === 'user') return '내 답변'
  const who = e.type === 'vendor_reply' || e.type === 'reply_timeout' ? '업체' : '항공사'
  return `${who} ${e.source === 'sms' ? '문자' : '메일'}`
}

/** 지역별 최신 카드 전체를 사용한다. 새 알림이 없어도 예보 수치는 갱신된다. */
export function weatherNotices(steps: Pick<Step, 'shown'>[], items: Item[]) {
  const latest = new Map<string, WeatherAdvice[]>()
  for (const { shown } of steps) {
    if (!shown.weather_area) continue
    latest.set(shown.weather_area, shown.weather ?? [])
  }
  return [...latest.values()].flat().filter((w) => items.some((i) =>
    i.id === w.item_id && i.outdoor && i.status !== 'cancelled' && i.location === w.area &&
    i.at && Date.parse(i.at) === Date.parse(w.start)))
}

/** 예보가 비어 있는 일정만 따로 표시한다. 같은 지역의 다른 경고는 유지한다. */
export function missingWeather(steps: Pick<Step, 'shown'>[], items: Item[]) {
  const latest = new Map<string, string[]>()
  for (const { shown } of steps) {
    if (shown.weather_area) latest.set(shown.weather_area, shown.weather_missing ?? [])
  }
  return items.filter(i => i.status !== 'cancelled' && i.outdoor && i.location && latest.get(i.location)?.includes(i.id))
    .map(i => i.name || i.id)
}

/** 실시간 감지에는 입력한 장소 대신 사용자가 따로 고른 지역을 쓴다. 지난 판단 기록은 알림이 아니다. */
export function activeWeather(items: Item[], data?: WeatherPanelStatus, recorded: WeatherAdvice[] = []) {
  if (!data || (!data.watches.length && !data.history.length)) return recorded
  return data.watches.flatMap(({ item_id, area, status, advice }) => {
    if (status !== 'ok' || !advice || advice.item_id !== item_id || advice.area !== area) return []
    const item = items.find(i => i.id === item_id)
    return item?.at && item.status !== 'cancelled' && Date.parse(item.at) === Date.parse(advice.start) ? [advice] : []
  })
}

export function deriveView(run: Run, pos: number, trip: Trip): TripView {
  const tz = trip.tz
  const steps = run.record.steps.slice(0, pos)
  const snap: Snapshot = pos ? steps[pos - 1] : run.record.initial
  const logOf = (s: Step) => run.log.find((l) => l.event_id === s.after_event)
  const byId = (id: string) => snap.items.find((i) => i.id === id)
  const flight = snap.items.find((i) => i.type === 'flight')
  const saved = snap.approved_ride
  const ride = saved && flight?.id === saved.flight_id && flight.status !== 'cancelled'
    && byId(saved.hotel_id)?.type === 'hotel' && byId(saved.hotel_id)?.status !== 'cancelled'
    && snap.proposals.some(p => p.status === 'approved' && p.proposal_id === saved.proposal_id && p.alternative_id === saved.alternative_id)
    ? saved : undefined

  const flightStep = findLast(steps, (s) => s.event.type === 'flight_arrival_changed' && logOf(s)?.decision !== 'silent_duplicate')
  const computed = findLast(steps, (s) => s.event.source !== 'weather' && s.shown.impact)
  // 공항에서 나오는 시간을 몰라 확실히 늦는 일정만 찾은 계산은, 같은 편의 도착이 다시 바뀌면 쓰지 않는다(새 시각에 늦는 일정이 없으면 계산이 오지 않는다)
  const outdated = computed?.shown.impact?.unconfirmed?.length && flightStep
    && steps.indexOf(flightStep) > steps.indexOf(computed) && flightStep.event.flight === computed.event.flight
  const analysis = outdated ? undefined : computed
  const offerIdx = steps.findLastIndex((s) => logOf(s)?.decision === 'intervene' && (s.shown.alternatives.length || s.shown.drafts.length))
  const offerStep = offerIdx >= 0 ? steps[offerIdx] : undefined

  let offer: Offer | null = null
  if (offerStep) {
    const before = offerIdx ? steps[offerIdx - 1].proposals : run.record.initial.proposals
    const created = offerStep.proposals.findLast((p) => (p.source_event_id ?? p.proposal_id.replace(/^PRP-/, '')) === offerStep.after_event)
      ?? offerStep.proposals.findLast((p) => !before.some((q) => q.proposal_id === p.proposal_id))
      ?? offerStep.proposals.find((p) => p.proposal_id === offerStep.shown.proposal_id) // 질문에 답한 단계의 제안은 원래 소식을 가리킨다
    const proposal = (created && snap.proposals.find((p) => p.proposal_id === created.proposal_id)) ?? null
    if (proposal?.status !== 'withdrawn' && proposal?.status !== 'expired') {
      offer = {
        alternatives: offerStep.shown.alternatives,
        drafts: offerStep.shown.drafts,
        proposal,
        recommended: proposal?.alternative_id ?? null,
        citations: logOf(offerStep)?.citations ?? [],
        why: offerStep.shown.why,
      }
    }
  }

  const rejectStep = findLast(steps, (s) => s.event.type === 'user_rejected' && logOf(s)?.decision === 'record_rejection')
  // 대체편을 거절하면 그 시점에 계산한 지상 대안과 초안만 표시한다.
  if (offer?.proposal?.status === 'rejected' && rejectStep?.shown.alternatives.length) {
    offer.alternatives = rejectStep.shown.alternatives
    offer.drafts = rejectStep.shown.drafts
    offer.citations = logOf(rejectStep)?.citations ?? []
  }
  const rejection = rejectStep ? {
    reason: rejectStep.event.reason, chosen: rejectStep.event.chosen_instead,
    hasDrafts: rejectStep.shown.drafts.some(d => d.kind !== 'schedule_diff'),
  } : null
  const status = offer?.proposal?.status
  const chosenId = status === 'rejected' ? rejection?.chosen : offer?.recommended
  const chosen = offer?.alternatives.find((a) => a.id === chosenId && a.pass) ?? null

  const appliedFlight = status === 'approved' && chosen?.kind === 'flight' && chosen.flight === flight?.flight
  const arrivals: Record<string, string> = {}
  const flights = snap.items.filter((i) => i.type === 'flight')
  for (const i of flights) {
    const applied = appliedFlight && i === flight
    const step = applied ? undefined : findLast(steps, (s) => s.event.type === 'flight_arrival_changed'
      && logOf(s)?.decision !== 'silent_duplicate' && (flights.length === 1 || s.event.flight === i.flight))
    const at = step?.event.after ?? (!applied && i === flight ? ride?.airport_arrive : undefined) ?? i.arrive
    if (at) arrivals[i.id] = at
  }
  const last = steps.length ? logOf(steps[steps.length - 1]) ?? null : null
  // ponytail: 질문 문구는 판단 사유의 "질문: " 뒤에서 읽는다. 기록에 질문 필드가 생기면 그 값으로 바꾼다
  const question = last?.decision === 'hold' && last.reason.startsWith('질문:')
    ? { text: last.reason.slice(3).trim(), field: nextEvent(run, pos)?.field }
    : null

  const car = snap.items.find((i) => i.type === 'rental' && i.vendor_status && i.vendor_status !== 'not_requested')
  let vendor: Vendor | null = null
  if (car?.vendor_status) {
    const replyStep = findLast(steps, (s) => (s.event.type === 'vendor_reply' || s.event.type === 'reply_timeout') && s.event.item === car.id)
    const quote = replyStep && (logOf(replyStep)?.citations[0]?.quote ?? replyStep.event.body)
    vendor = {
      status: car.vendor_status, card: car.home_card, deadline: car.reply_deadline,
      reply: replyStep && quote && replyStep.event.type === 'vendor_reply' ? { quote, at: replyStep.event.occurred_at } : undefined,
    }
  }

  const withdrawn = snap.proposals.some((p) => p.status === 'withdrawn' || p.status === 'expired') && !offer
  const stage: Stage = question ? 'question'
    : status === 'approved' ? 'approved'
      : status === 'rejected' ? 'rejected'
        : offer ? 'intervene'
          : withdrawn ? 'withdrawn' : 'normal'
  const impact = analysis?.shown.impact ?? null
  const done = new Set(['rescheduled', 'cancelled'])
  // 챗봇으로 시각을 바꾼 일정은 기록의 위험 판단이 옛 시각 기준이라 쓰지 않는다
  // 이동 제안이 없어도 확실히 늦는 일정(공항에서 나오는 시간 모름)은 표시한다
  // 그 계산은 일정을 고칠 때마다 서버가 다시 하므로 옮긴 일정도 그대로 믿는다
  const offerRisks = exitUnknown(impact, snap.items) && impact && !offer ? impact.at_risk.filter((id) => byId(id) && byId(id)?.status !== 'cancelled')
    : offer && impact ? impact.at_risk.filter((id) => !done.has(byId(id)?.status ?? '') && !byId(id)?.chat_edited) : []
  const delayImpact = snap.delay_impact
  const reportedRisks = delayImpact?.at_risk.filter((id) => byId(id)?.status !== 'cancelled') ?? []
  const openRisks = [...new Set([...offerRisks, ...reportedRisks])]

  // 지운 약속(#167)의 지각 연락 초안은 보여 주지 않는다
  const late = impact?.at_risk.filter((id) => byId(id)?.type === 'appointment') ?? []
  if (offer && late.length && late.every((id) => byId(id)?.status === 'cancelled')) offer.drafts = offer.drafts.filter((d) => d.kind !== 'late_notice')

  const sources: TripView['sources'] = {}
  for (const s of steps) sources[s.event.source_record_id] = { label: sourceLabel(s.event), body: s.event.body }

  return {
    tz, budget: run.record.budget, maxTransfers: run.entry.options?.max_transfers ?? trip.max_transfers, stage, items: snap.items, flight,
    ride,
    arrival: flight && arrivals[flight.id], arrivals,
    arrivalSource: !appliedFlight && flightStep?.event.body ? { source_record_id: flightStep.event.source_record_id, quote: flightStep.event.body } : undefined,
    impact, impactCitations: analysis ? logOf(analysis)?.citations ?? [] : [],
    openRisks, delayImpact, offer, chosen, rejection, question, vendor, last, sources, weather: weatherNotices(steps, snap.items),
    weatherMissing: missingWeather(steps, snap.items),
  }
}

/** 공항에서 나오는 시간을 몰라 확실히 늦는 일정만 찾은 계산인지. 항공편이 아닌 확인 필요 일정은 앞 일정에 60분 머문다고 볼 때만 늦는다 */
export const exitUnknown = (impact: Impact | null | undefined, items: Item[]) =>
  !!impact?.unconfirmed?.some((id) => items.find((i) => i.id === id)?.type === 'flight')

export function delayWarning(v: TripView, item: Item): string | undefined {
  if (item.status === 'cancelled') return
  // 공항에서 나오는 시간을 모르면 이동 제안이 없다: 확실히 늦는 일정은 종류와 관계없이 여기서 표시한다
  if (v.delayImpact?.at_risk.includes(item.id) || (exitUnknown(v.impact, v.items) && v.openRisks.includes(item.id))) {
    if (item.type === 'hotel') return '마감 초과 위험'
    if (item.type === 'rental') return '픽업 위험'
    return '지각 예상'
  }
  // 앞 일정에 60분 머문다고 볼 때만 늦는 일정(항공편은 짐 찾는 시간을 모른다는 표시라 뺀다)
  // 이동편을 승인했으면 그 도착 시각을 따른다
  if (v.delayImpact?.maybe?.includes(item.id)
    || (item.type !== 'flight' && v.stage !== 'approved' && v.impact?.unconfirmed?.includes(item.id))) return '지각 가능 · 앞 일정 60분 가정'
  if (v.delayImpact?.unconfirmed.includes(item.id)) return '이동 시간 확인 필요'
}

export const altName = (trip: Trip, a: Alternative) =>
  a.flight ?? a.name ?? trip.alternatives.find((option) => option.id === a.id)?.name ?? a.id

export const altCost = (a: Alternative) =>
  a.cost === null ? '요금 미확인' : a.kind === 'flight' ? `항공편 변경 ${won(a.cost)} · 도착 후 이동비 별도` : won(a.cost)

export const altArrival = (a: Alternative, tz: string) => {
  const hotel = `${hhmm(a.arrive, tz)} 숙소 도착`
  return a.airport_arrive ? `${hhmm(a.airport_arrive, tz)} 공항 도착 · 택시 직행 시 ${hotel}` : hotel
}

export const altTravelMin = (trip: Trip, a: Alternative) => a.travel_min ?? trip.alternatives.find((o) => o.id === a.id)?.travel_min
