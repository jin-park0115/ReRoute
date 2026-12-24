// 기록의 코드 값(판단 종류, 초안 종류, 업체 회신 상태 …)을 사용자 문구로 바꾸는 표. 판단은 하지 않는다.
import { BedDouble, CalendarDays, CarFront, Coffee, Fish, Landmark, PlaneLanding, ShoppingBag, Ticket, Users, Utensils, Waves, type LucideIcon } from 'lucide-react'
import type { DecisionKind, DraftKind, PlaceCategory, RunLogLine, TripEvent, VendorStatus } from '../../types/records'
import { INTERESTS } from '../../services/onboarding'
import { hhmm, type TripView } from '../../services/tripView'
import type { Tone } from './ui'

const ITEM_ICON: Record<string, LucideIcon> = {
  flight: PlaneLanding, rental: CarFront, appointment: Utensils, hotel: BedDouble, ticket: Ticket,
}
export const iconFor = (type: string) => ITEM_ICON[type] ?? CalendarDays

/** 종류별 색: 내 일정의 종류 표시와 같은 색을 홈·예약·빠른 질문에도 쓴다 */
export const TINT: Record<string, string> = {
  식당: 'bg-[#fdebf2] text-[#bf3a6b]', 카페: 'bg-[#fdebf2] text-[#bf3a6b]',
  항공: 'bg-[#e8f1fd] text-[#1d5fb8]', 숙소: 'bg-[#efeafd] text-[#5b49b8]', 렌터카: 'bg-[#e6f4ef] text-[#20765a]',
}

const CATEGORY: Record<string, string> = { flight: '항공', rental: '렌터카', appointment: '약속', hotel: '숙소', ticket: '입장권' }
// ponytail: 일정 이름의 낱말로 가른다. 예약 메일에서 업종(식당·카페…)을 읽게 되면 그 값으로 바꾼다
const PLACE_KINDS: [RegExp, string, LucideIcon][] = [
  [/식당|레스토랑|맛집|다이닝|흑돼지|횟집|고깃집|국수|저녁 식사|점심 식사|restaurant|bistro/i, '식당', Utensils],
  [/카페|커피|베이커리|디저트|cafe|coffee/i, '카페', Coffee],
  [/박물관|미술관|전시|공연|관람/, '관람', Landmark],
  [/해변|바다|오름|산책|공원|폭포/, '관광', Waves],
  [/수족관|체험/, '체험', Fish],
  [/시장|쇼핑/, '쇼핑', ShoppingBag],
]
/** 일정 카드의 종류 이름과 아이콘. 약속·입장권은 이름으로 식당·카페 등을 구분하고, 이름('우진해장국')으로 모르면 넣을 때 고른 종류로 한다 */
export function itemKind(type: string, name?: string | null, kind?: PlaceCategory): { category: string; icon: LucideIcon } {
  const byWords = (text?: string | null) => PLACE_KINDS.find(([re]) => re.test(text ?? ''))
  const found = type === 'appointment' || type === 'ticket' ? byWords(name) ?? byWords(INTERESTS.find((x) => x.id === kind)?.label) : undefined
  if (found) return { category: found[1], icon: found[2] }
  return { category: CATEGORY[type] ?? '일정', icon: type === 'appointment' ? Users : iconFor(type) }
}

// ponytail: 공항 코드 표기만. 공항이 늘면 여행 데이터에 이름을 싣는다
const AIRPORT: Record<string, string> = { CJU: '제주', GMP: '김포', ICN: '인천', PUS: '부산' }
export const airport = (code?: string | null) => (code && AIRPORT[code]) || code || ''

// 항공편 카드 그림: 일본 공항이면 일본, 그 밖은 제주. 도착 현지 시각 06:00~18:59는 낮, 나머지는 밤
const JAPAN = new Set(['NRT', 'HND', 'KIX', 'ITM', 'NGO', 'FUK', 'CTS', 'OKA'])
export function heroScene(code: string | null | undefined, iso: string, tz: string) {
  const hour = Number(hhmm(iso, tz).slice(0, 2))
  return { place: code && JAPAN.has(code) ? 'japan' : 'jeju', night: hour < 6 || hour >= 19 } as const
}

export const DRAFT_ORDER: DraftKind[] = ['flight_change_request', 'vendor_request', 'appointment_change', 'late_notice', 'hotel_notice', 'schedule_diff']
export const DRAFT_LABEL: Record<DraftKind, string> = {
  vendor_request: '렌터카 업체에 · 픽업 변경',
  late_notice: '약속 상대에게 · 늦는다고 알리기',
  appointment_change: '약속 상대에게 · 시간 바꾸기',
  hotel_notice: '숙소에 · 늦은 체크인',
  schedule_diff: '동행에게 · 바뀐 일정',
  flight_change_request: '항공사에 · 항공편 변경',
}

export const VENDOR: Record<VendorStatus, { text: string; tone: Tone }> = {
  not_requested: { text: '확정 전', tone: 'neutral' },
  waiting: { text: '업체 답을 기다려요', tone: 'neutral' },
  confirmed: { text: '업체가 확인했어요', tone: 'ok' },
  declined: { text: '업체가 거절했어요', tone: 'warn' },
  timeout: { text: '답이 없어요', tone: 'warn' },
}

export const REJECT_REASON: Record<string, string> = {
  cost_over: '비용 부담', transfer_inconvenient: '환승 불편', time_mismatch: '시간이 맞지 않음', custom: '직접 입력한 이유',
}

const DECISION: Partial<Record<DecisionKind, string>> = {
  intervene: '일정 변경이 필요해요',
  silent_duplicate: '이미 받은 변경 안내라 다시 알리지 않았어요',
  silent_no_impact: '일정에 영향이 없는 소식이에요',
  resume_silent: '답변을 반영했어요. 일정에 문제가 없어요',
  resume_resolved: '업체가 변경을 확인했어요',
  correct: '도착 시각이 다시 바뀌어 앞선 제안을 취소했어요',
  apply_approved: '이동 계획을 일정에 반영했어요',
}

function remainingRisks(count: number) {
  return count ? ` 일정 ${count}건은 조정이 필요해요.` : ''
}

export function rejectionSummary(v: TripView) {
  const drafts = v.rejection?.hasDrafts ? ' 보낼 문구도 준비했어요.' : ''
  return '기존 일정과 예약은 그대로예요.' + remainingRisks(v.openRisks.length) + drafts
}

/** 이벤트를 처리한 직후 띄울 한 줄 */
export function decisionToast(log: RunLogLine | undefined, event: TripEvent, riskCount: number): string {
  if (!log) return '새 소식이 도착했어요'
  if (log.decision === 'record_rejection') {
    const action = event.chosen_instead ? '이 방법을 더 좋아한다고 기억할게요.' : '추천을 받지 않았어요.'
    return action + ' 기존 일정은 그대로예요.' + remainingRisks(riskCount)
  }
  if (event.source === 'weather' && log.decision === 'intervene') return '야외 일정의 기상 예보를 확인해 주세요'
  if (event.type === 'reply_timeout') return '업체가 답하기로 한 시간이 지났어요'
  if (event.type === 'vendor_reply' && log.decision !== 'resume_resolved') return '업체 답을 확인해 주세요'
  if (log.decision === 'hold') return log.reason.startsWith('질문:') ? '확인이 필요한 정보가 있어요' : '지금은 반영할 수 없어요. 최신 정보를 확인해 주세요'
  return DECISION[log.decision] ?? '새 소식이 도착했어요'
}
