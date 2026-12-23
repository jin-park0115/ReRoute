// 루티가 먼저 꺼내는 말. 루티 화면과 홈·내 일정이 같은 규칙으로 정한다
import { flightNotices } from '../components/bookings/GmailNotice'
import type { Page } from '../components/common/ui'
import type { Run, WeatherPanelStatus } from '../types/records'
import type { OnboardingTrip, SlackStatus } from './api'
import { deriveAlerts, openAlerts } from './alerts'
import type { TripView } from './tripView'

export type Say = [string, string]
/** urgent: 풀리거나 확인할 때까지 사이렌으로 말한다. 아니면 루티를 열 때까지만 알린다 */
export interface Call { key: string; say: Say; urgent: boolean }
export interface DemoNews extends Call { title: string; lines: string[]; to?: { label: string; page: Page }; ask?: string; stop?: boolean }

/** 시연 이벤트를 루티의 말로 바꾼다. 서버 여행은 시연 이벤트를 모르므로 화면의 기록에서 만든다.
 *  영향이 없거나 겹치는 소식은 침묵하고, 그 전에 말하던 일이 남았으면 계속 말한다. 사용자가 고르거나 답하면 끝난다 */
export function demoNews(run: Run, pos: number, v: TripView): DemoNews | null {
  for (let k = Math.min(pos, run.record.steps.length) - 1; k >= 0; k--) {
    const { event, after_event: key } = run.record.steps[k]
    if (event.source === 'user') return null
    const log = run.log.find(l => l.event_id === key)
    if (!log || log.decision.startsWith('silent') || log.decision === 'clue_only_unverified') continue
    const quote = event.body ? [`“${event.body}”`] : []
    const change = /· (.+?) \d\d\/\d\d (\d\d:\d\d) → \d\d\/\d\d (\d\d:\d\d) \(/.exec(log.reason)
    const moved = change ? [`${change[1]} · ${change[2]} → ${change[3]}`] : []
    switch (log.decision) {
      case 'hold':
        if (v.question) return { key, urgent: true, say: ['알려 주실 게', '하나 있어요!'], title: '하나만 알려 주세요', lines: [v.question.text], ask: v.question.field }
        if (event.source === 'weather') return { key, urgent: false, say: ['아직 예보가', '부족해요'], title: '날씨를 아직 판단하지 못했어요', lines: [log.reason] }
        return v.impact?.at_risk.length ? { key, urgent: true, say: ['다음 일정에', '늦을 수 있어요!'], title: '확인이 필요한 일정이 있어요',
          lines: [...quote, '추천할 이동편을 아직 찾지 못했어요. 루티에게 물어보세요.'] } : null
      case 'intervene': {
        if (event.source === 'weather') {
          const w = v.weather?.[0]
          const stop = v.weather?.some(x => x.restrict_travel)
          const kind = w?.hazards?.length === 1 ? w.hazards[0] : w?.hazards?.length ? '나쁜 날씨' : '비'
          return { key, urgent: true, stop: !!stop, say: stop ? ['지금은 이동을', '미루는 게 좋아요'] : ['일정 시간에', `${kind} 예보가 있어요`],
            title: stop ? '지금은 이동을 추천하지 않아요' : `일정 시간에 ${kind} 예보가 있어요`,
            lines: [...(v.weather ?? []).map(x => x.name), stop ? '공식 기상 정보를 먼저 확인해 주세요.' : '시간을 옮기거나 실내로 바꿀 수 있어요. 루티에게 말해 주세요.'] }
        }
        const to = v.offer?.alternatives.some(a => a.pass) ? { label: '이동 방법 보기', page: 'alternatives' as const }
          : v.offer?.drafts.length ? { label: '보낼 문구 보기', page: 'messages' as const } : undefined
        if (event.type === 'reply_timeout') return { key, urgent: true, say: ['업체가 답할 시간이', '지났어요'], title: '업체가 아직 답하지 않았어요', lines: ['기다리지 않아도 되는 다른 이동 방법을 확인해 주세요.'], to }
        if (event.type === 'vendor_reply') return { key, urgent: true, say: ['업체 답을', '확인해 주세요'], title: '업체 답을 확인해 주세요', lines: quote, to }
        const alert = openAlerts(deriveAlerts(run, pos, v.tz))[0]
        return { key, urgent: true, say: ['다음 일정에', '늦을 수 있어요!'], title: alert?.title ?? '확인할 일정이 있어요', lines: [alert?.detail, alert?.item_names].filter(x => !!x) as string[], to }
      }
      case 'resume_resolved':
        return { key, urgent: false, say: ['업체가 변경을', '확인했어요!'], title: '업체가 변경을 확인했어요', lines: quote, to: { label: '바뀐 일정 보기', page: 'itinerary' } }
      case 'correct':
        return { key, urgent: false, say: ['도착 시각이', '다시 바뀌었어요'], title: '도착 시각이 정정됐어요', lines: [...quote, '앞서 드린 제안은 취소했어요.'] }
      case 'change_proposed':
        return { key, urgent: false, say: ['Slack에서 시간을', '바꾸자고 해요'], title: 'Slack에서 일정 변경 이야기가 나왔어요', lines: [...moved, '아직 정해지지 않아 일정은 그대로 두었어요.'] }
      case 'change_confirmed':
        return { key, urgent: false, say: ['Slack에서 바뀐', '시간이 정해졌어요'], title: 'Slack에서 바뀐 시간이 정해졌어요', lines: [...moved, '내 일정에 반영할지 확인해 주세요.'] }
      default:
        return null
    }
  }
  return null
}

type Notice = NonNullable<ReturnType<typeof flightNotices>[number]>
export const mailKey = (n: Notice) => `mail:${n.flight}:${n.cancelled ? 'cancelled' : n.after ?? 'unclear'}`

/** 놓칠 일정이 있는 변경. 메일로 이미 알린 변경은 메일 쪽에서 말한다 */
export const lateReview = (trip: OnboardingTrip | null) => !!trip && !flightNotices(trip.gmail_monitor).length && !!trip.response_review
  && trip.response_review.status !== 'dismissed' && trip.response_review.entries.some(e => /결항|어려워요|늦을 수|초과/.test(e.reason))

/** 내 여행의 급한 소식. seen: '확인했어요'로 넘긴 소식 */
export function urgentCall(trip: OnboardingTrip | null, seen: string[]): Call | null {
  if (!trip || trip.expires_at) return null
  const n = flightNotices(trip.gmail_monitor).find(x => !x.user_confirmed && !seen.includes(mailKey(x)))
  if (n) return { key: mailKey(n), urgent: true, say: n.cancelled ? [`${n.flight}편이`, '결항됐어요!']
    : n.unclear ? [`${n.flight}편에`, '바뀐 소식이 왔어요'] : [`${n.flight}편 시간이`, '바뀌었어요!'] }
  return lateReview(trip) ? { key: 'late:' + trip.response_review!.key, urgent: true, say: ['다음 일정에', '늦을 수 있어요!'] } : null
}

/** 답이 필요 없거나 급하지 않은 새 소식. placed: 루티 대화에서 이미 본 소식 */
export function newCall(trip: OnboardingTrip | null, slack: SlackStatus | undefined, live: WeatherPanelStatus | undefined, placed: string[]): Call | null {
  if (!trip || trip.expires_at) return null
  const inChat = new Set(trip.chat.map(m => m.card?.card_id))
  const fresh = (keys: string[]) => keys.find(k => !placed.includes(k))
  const asked = fresh((trip.gmail_monitor?.unverified ?? []).map(q => `unverified:${q.id}`))
  if (asked) return { key: asked, urgent: false, say: ['항공편 메일이 왔어요', '맞는지 봐 주세요'] }
  const talk = fresh((slack?.notices ?? []).filter(n => !n.resolution && !(n.card && inChat.has(n.card.card_id))).map(n => 'slack:' + n.title + n.summary))
  if (talk) return { key: talk, urgent: false, say: ['Slack에서', '새 소식이 왔어요'] }
  const reply = fresh((trip.vendor_replies ?? []).map(x => `reply:${x.item_id}:${x.received}`))
  if (reply) return { key: reply, urgent: false, say: ['업체에서', '답이 왔어요'] }
  const weather = live && live.trip_key === (trip.instance_id ?? trip.trip_id)
    && fresh(live.watches.filter(w => w.status === 'ok' && w.advice && w.recommend?.status !== 'dismissed').map(w => `weather:${w.item_id}`))
  return weather ? { key: weather, urgent: false, say: ['일정 시간의', '날씨를 확인해 주세요'] } : null
}
