import { connectionStatus } from '../components/chat/Connections'
import { useState } from 'react'
import { FlightQuestions, type AnswerFlight } from '../components/bookings/FlightQuestions'
import { answerFlight, ApiError, type OnboardingTrip } from '../services/api'
import { ChevronRight, CloudRain } from 'lucide-react'
import { plainWarning } from '../services/plainText'
import { itemKind, TINT, VENDOR, rejectionSummary } from '../components/common/labels'
import { BottomBar, Evidence, Line, type LineProps, type PageProps } from '../components/common/ui'
import { HeroCarousel } from '../components/home/HeroCarousel'
import { FlightNotice, flightNotices, flightStatus, Priority, basis } from '../components/bookings/GmailNotice'
import { deriveAlerts, itemTime, missedItems, needsNewTime, nextItem, openAlerts } from '../services/alerts'
import { activeWeather, allMissCheckin, altName, dayKey, dayLabel, delayWarning, exitUnknown, hhmm, minutesBetween, when, type Trip, type TripView } from '../services/tripView'
import type { Item } from '../types/records'

const HEAD: Record<TripView['stage'], (v: TripView, trip: Trip) => [string, string]> = {
  normal: (v) => v.impact?.at_risk.length  // 위험이 남았는데 제안 없이 보류된 경우: "예정대로"라고 하지 않는다
    ? ['확인이 필요한\n일정이 있어요', '추천할 이동편을 아직 찾지 못했어요. 루티에게 물어보세요.']
    : ['여행 일정은\n예정대로예요', v.impact ? '바뀐 소식이 있지만 모든 일정을 지킬 수 있어요.' : '바뀌는 게 있으면 바로 알려 드릴게요.'],
  question: () => ['확인할 정보가\n하나 있어요', '답에 따라 일정이 달라질 수 있어요.'],
  intervene: (v) => [
    v.openRisks.length ? `일정 ${v.openRisks.length}건을\n조정해야 해요` : '이동 방법을\n확인해 주세요',
    v.impact?.at_risk.some((id) => v.items.find((i) => i.id === id)?.type === 'hotel')
      ? '숙소 체크인 마감도 지키기 어려워요.' : '숙소 체크인은 시간 안에 가능해요.',
  ],
  approved: (v) => ['이동 계획을\n일정에 반영했어요',
    v.chosen?.kind === 'flight' ? (v.flight?.vendor_status === 'confirmed' ? '항공사에서 변경을 확인했어요.' : '항공권 변경은 항공사에 직접 확인해 주세요.')
      : v.vendor?.status === 'confirmed' ? '렌터카 업체가 변경을 확인했어요.'
      : v.vendor?.status === 'waiting' ? '렌터카 업체의 확인을 기다리고 있어요.' : '남은 일정을 확인해 주세요.'],
  rejected: (v, trip) => ['추천을 거절했어요',
    `${v.chosen ? `${altName(trip, v.chosen)} 쪽을 더 좋아한다고 기억할게요. ` : ''}${rejectionSummary(v)}`],
  withdrawn: (v) => v.last?.decision === 'correct'
    ? ['도착 시각이\n정정됐어요', '모든 일정을 지킬 수 있어요. 앞서 드린 제안은 취소했어요.']
    : ['앞선 제안을\n취소했어요', v.last && !v.last.reason.includes('근거 확인 필요') ? v.last.reason : '최신 일정 기준으로 다시 확인해 주세요.'], // 서버의 내부 점검 문구는 보여 주지 않는다
}

/** 오늘 일정 한 줄. 시각은 기록 값, 상태 배지는 기록의 위험 항목·업체 상태 */
function itemLine(i: Item, v: TripView, trip: Trip, base: string, missed: string[], mailWarning?: string): LineProps | null {
  if (i.status === 'cancelled') return null
  const t = v.impact?.new_times ?? {}
  const risk = v.openRisks.includes(i.id) || missed.includes(i.id)
  const { icon, category } = itemKind(i.type, i.name, i.place_category)
  const tint = TINT[category]
  const warning = delayWarning(v, i)
  const at = i.at ?? i.pickup_at ?? i.checkin_until
  if (!warning && mailWarning && at) return { icon, tint, time: when(at, v.tz, base || at), title: i.name,
    detail: plainWarning(mailWarning), badge: { text: '확인 필요', tone: 'warn' } }
  if (warning && at) return { icon, tint, time: when(at, v.tz, base || at), title: i.name, detail: i.location,
    badge: { text: warning, tone: 'warn' } }
  // 도착이 픽업보다 늦는데 공항에서 업체까지 걸리는 시간을 몰라 계산하지 못한 렌터카: 아무 표시가 없으면 괜찮은 줄 안다
  const landing = missedItems([i, ...v.items.filter((x) => x.type === 'flight')], v.arrivals)[i.id]
  if (i.type === 'rental' && i.pickup_at && landing && !risk && !i.vendor_status && v.impact
    && !Object.keys(t).some((k) => k.startsWith('rental_counter')))
    return { icon, tint, time: when(i.pickup_at, v.tz, base), title: '렌터카 픽업',
      detail: `비행기 도착 ${when(landing, v.tz, i.pickup_at)} · ${i.closes ? `${i.closes} 마감 전에` : '영업시간 안에'} 갈 수 있는지 업체에 확인해 주세요`,
      badge: { text: '확인 필요', tone: 'warn' } }
  if (i.type === 'rental' && i.pickup_at) {
    const card = i.home_card ? { text: i.home_card, tone: i.vendor_status ? VENDOR[i.vendor_status].tone : 'neutral' as const } : undefined
    const detail = i.vendor_status === 'waiting' && t[i.id]
      ? `${when(t[i.id], v.tz, base)} 픽업 요청 · ${i.reply_deadline ? `${hhmm(i.reply_deadline, v.tz)}까지 ` : ''}회신 대기`
      : risk && t.rental_counter ? `${i.closes} 마감 · ${hhmm(t.rental_counter, v.tz)} 카운터 도착 예상`
        : `${i.name} · ${i.closes ? `${i.closes} 마감` : '마감 시각 확인 필요'}${t.pickup_done && !i.vendor_status ? ` · ${hhmm(t.pickup_done, v.tz)} 인수 완료 예상` : ''}`
    return { icon, tint, time: when(i.pickup_at, v.tz, base), title: '렌터카 픽업', detail, badge: missed.includes(i.id) ? { text: '변경 필요', tone: 'warn' } : card ?? (risk ? { text: '변경 필요', tone: 'warn' } : undefined) }
  }
  if (i.type === 'appointment' && i.at) {
    const detail = `${i.location ?? '장소 미정'}${risk && t.airport_exit ? ` · 공항 출발은 ${hhmm(t.airport_exit, v.tz)}` : ''}`
    const late = i.chat_edited && v.impact?.at_risk.includes(i.id) // 옛 시각 기준 위험: 새 시각의 판단은 챗봇 답에만 있다
    return { icon, tint, time: when(i.at, v.tz, base || i.at), title: i.name, detail: late ? '지각 여부는 루티에게 확인해 주세요' : detail,
      badge: risk ? { text: '지각 예상', tone: 'warn' } : i.chat_edited && !i.added_by ? { text: '루티가 변경', tone: 'neutral' } : undefined }
  }
  if (i.type === 'hotel' && i.checkin_until) {
    const late = (v.offer && v.impact?.at_risk.includes(i.id)) || missed.includes(i.id)
    const c = v.chosen
    return {
      icon, tint, time: hhmm(i.checkin_until, v.tz), title: '체크인 마감',
      detail: c ? `${altName(trip, c)}${c.kind === 'flight' ? ' + 택시 직행' : ''} 이용 시 ${hhmm(c.arrive, v.tz)} 도착`
        : allMissCheckin(v.offer) ? '숙소에 늦은 체크인을 문의해 주세요.' : late ? '체크인 시간을 확인해 주세요' : i.name,
      badge: late ? { text: '마감 초과 위험', tone: 'warn' } : c ? { text: `${minutesBetween(c.arrive, i.checkin_until)}분 여유`, tone: 'ok' } : undefined,
    }
  }
  return null // 오늘 일정이 아닌 항목(입장권 등)은 내 일정에서 보여 준다
}

/** 홈에 보일 하루. 내 일정과 같은 기준(시연은 장면 시각, 그 밖에는 실제 오늘)으로
 *  여행 전이면 첫날을 '다가오는 일정'으로, 여행 중·후면 오늘만 */
export function homeDay(items: Item[], ref: string, tz: string): { upcoming: boolean; day: string; anchor: string } {
  const times = items.map(itemTime).filter((t): t is string => !!t)
    .sort((a, b) => Date.parse(a) - Date.parse(b))
  const today = dayKey(ref, tz)
  const first = times[0]
  return first && today < dayKey(first, tz) ? { upcoming: true, day: dayKey(first, tz), anchor: first } : { upcoming: false, day: today, anchor: ref }
}

export function HomePage({ r, trip, go, demo }: PageProps) {
  const v = r.view!
  const base = v.flight?.arrive ?? ''
  const live = r.weather.linked ? r.weather.data : undefined
  // 추천과 버튼은 루티에만 둔다. '그대로 둘게요'를 고른 예보는 다시 알리지 않는다
  const weather = activeWeather(v.items, live, v.weather)
    .filter((w) => live?.watches.find((x) => x.item_id === w.item_id)?.recommend?.status !== 'dismissed')
  const missing = live?.watches.length ? [] : v.weatherMissing ?? []
  const hasWeather = weather.length > 0 || missing.length > 0
  const weatherLine = weather.length
    ? `${weather[0].name}${weather.length > 1 ? ` 외 ${weather.length - 1}건` : ''} · ${weather.some((w) => w.restrict_travel) ? '지금은 이동을 추천하지 않아요.' : '루티에서 확인해 보세요.'}`
    : `${missing.join(', ')} · 아직 예보가 없어요.`
  const noMeetingRoute = v.stage === 'intervene' && v.offer?.alternatives.some((a) => a.kind !== 'flight' && a.kept != null)
    && !v.offer.alternatives.some((a) => a.pass)
  const needsDelayFollowup = !!(v.delayImpact?.at_risk.length || v.delayImpact?.unconfirmed.length)
  // 개인 Gmail 항공사 메일: 영향 계산을 보류해도 지연·결항 자체는 '예정대로'로 덮지 않는다
  const monitor = r.personalTrip?.gmail_monitor
  const [answered, setAnswered] = useState('')
  const answer: AnswerFlight = async (...args) => {
    try {
      const res = await answerFlight(...args)
      r.sync(res.trip)
      setAnswered(res.reply)
    } catch (e) {
      setAnswered(e instanceof ApiError && e.status < 500 ? e.message : '답을 보내지 못했어요. 잠시 뒤 다시 시도해 주세요.')
    }
  }
  const notices = flightNotices(monitor)
  const cancellation = needsDelayFollowup ? notices.find(n => n.cancelled) : undefined
  const mail = cancellation ?? notices.find(n => n.cancelled || n.unclear || n.after !== n.before) ?? monitor?.notice
  const status = flightStatus(monitor, mail)
  const mailChange = v.stage === 'normal' && mail && !mail.unclear
    && (mail.cancelled || (!!mail.after && !!mail.before && Date.parse(mail.after) !== Date.parse(mail.before))) ? mail : null
  // 위험 계산 뒤에도 항공편 소식은 제목에 남기고, 대응 안내만 상황에 맞춰 바꾼다.
  const mailTitle = !mailChange ? null : mailChange.cancelled ? `${mailChange.flight} 결항\n안내를 받았어요`
    : `${mailChange.flight} 도착이\n${hhmm(mailChange.after!, v.tz)}으로 ${Date.parse(mailChange.after!) > Date.parse(mailChange.before!) ? '늦어졌어요' : '앞당겨졌어요'}`
  const hasRisk = !!v.impact?.at_risk.length
  const marked = hasRisk || !!Object.keys(monitor?.notice?.warnings ?? {}).length // 아래 일정 줄마다 주의가 붙는다
  const weatherOnly = hasWeather && v.stage === 'normal' && !hasRisk && !needsDelayFollowup && !mailChange && !mail?.unclear
  // 공항에서 나오는 시간을 몰라 확실히 늦는 일정만 찾은 경우에는 택시 견적보다 메일의 새 도착 시각과 우선 조치를 먼저 보여 준다
  const taxiHelp = v.stage === 'normal' && hasRisk && !exitUnknown(v.impact, v.items) && !mail?.cancelled && Object.keys(r.personalTrip?.taxi_airports ?? {}).length
  const delayTitle = '지각 영향으로\n확인할 일정이 있어요'
  const followup = '루티에서 남은 일정과 다음 조치를 확인해 주세요.'
  const [title, sub] = cancellation
    ? [`${cancellation.flight} 결항\n안내를 받았어요`, `${delayTitle.replace('\n', ' ')}. ${followup}`]
    : needsDelayFollowup
    ? [delayTitle, mailTitle ? `${mailTitle.replace('\n', ' ')}. ${followup}` : followup]
    : noMeetingRoute
      ? ['약속에 맞는 이동편을\n찾지 못했어요', '이동 방법별 도착 시각과 제외 이유를 확인해 주세요.']
    : weatherOnly
      ? [weather.length ? `일정 시간에\n${[...new Set(weather.flatMap((w) => w.hazards?.length ? w.hazards : ['비']))].join('·')} 예보가 있어요` : '예보를 확인하지\n못한 일정이 있어요', weatherLine]
    : taxiHelp
      ? [mailTitle ?? '확인이 필요한\n일정이 있어요', v.items.some((i) => ['hotel', 'appointment'].includes(i.type) && i.status !== 'cancelled')
        ? '루티에게 “공항 택시 견적 보여줘”라고 물어보세요. 숙소나 약속에 맞춰 도착할 수 있는지 확인해요.'
        // 견적에는 목적지(숙소·약속)와 수하물 여부가 필요하다: 없으면 그것부터 안내
        : '추천할 이동편을 정하지 못했어요. 루티에게 “서울역에서 경복궁까지 택시비 얼마야?”처럼 출발지와 목적지를 알려 주세요.']
    : mailChange && mailTitle
      ? [mailTitle, marked
          ? '기존 예약은 그대로예요. 아래에서 확인이 필요한 일정을 살펴보세요.'
          : mailChange.priority ? '기존 예약은 그대로예요. 아래 일정부터 확인해 주세요.' : '바뀐 시각 기준으로 남은 일정을 루티에서 확인해 주세요.']
    : status && v.stage === 'normal' && !hasRisk
      ? [status, mail?.unclear ? '예약은 그대로예요. 받은 항공사 메일에서 바뀐 내용을 확인해 주세요.' : '예약은 그대로예요. 바뀐 게 있으면 바로 알려 드릴게요.']
    // 연결이 없으면 알려 드린다고 약속하지 않는다
    : v.stage === 'normal' && !v.impact && r.personalTrip && !Object.values(connectionStatus(r.personalTrip as OnboardingTrip)).some(Boolean)
      && !['active', 'retry'].includes(r.personalTrip.gmail_monitor?.watch?.status ?? '')
      ? ['여행 일정은\n예정대로예요', '지금 일정대로 움직이면 돼요.']
    : HEAD[v.stage](v, trip)
  const run = r.run!
  const alerts = openAlerts(deriveAlerts(run, r.pos, v.tz))
  // 시연의 '지금'은 마지막으로 받은 소식의 시각(처음이면 첫 소식 직전)
  const now = (r.pos ? run.record.steps[r.pos - 1] : run.record.steps[0])?.event.occurred_at ?? live?.now ?? base
  const flight = mail && v.items.find(i => i.type === 'flight' && i.status !== 'cancelled'
    && (mail.flight_id ? i.id === mail.flight_id : i.flight === mail.flight))
  const arrivals = { ...v.arrivals }
  for (const n of notices) {
    if (n.flight_id && n.after) arrivals[n.flight_id] = n.after
  }
  const hero = flight && mail?.after && !status
    ? { ...v, flight, arrival: mail.after, arrivals: { ...arrivals, [flight.id]: mail.after } } : { ...v, arrivals }
  const missed = missedItems(v.items, hero.arrivals)
  const unchecked = needsNewTime(v.items, missed, !!v.impact, mail?.after)
  const adjusting = v.items.filter((i) => v.impact?.at_risk.includes(i.id) && i.status !== 'rescheduled').map((i) => i.id)
  const shown = homeDay(v.items, demo ? now : live?.now ?? new Date().toISOString(), v.tz)
  const onDay = (i: Item) => { const at = i.at ?? i.pickup_at ?? i.checkin_until; return !!at && dayKey(at, v.tz) === shown.day }
  const lines = v.items.filter(onDay)
    .sort((a, b) => Date.parse((a.at ?? a.pickup_at ?? a.checkin_until)!) - Date.parse((b.at ?? b.pickup_at ?? b.checkin_until)!))
    .map((i) => itemLine(i, v, trip, shown.anchor, unchecked, monitor?.notice?.warnings?.[i.id]))
    .filter((l): l is LineProps => !!l)
  const q = v.question
  const answers = [true, false].map((value) => ({
    value, action: r.actions.find((a) => a.event.type === 'user_answer' && a.event.field === q?.field && a.event.value === value),
  }))
  const offer = v.offer
  const canCompare = offer?.proposal?.status === 'pending_approval' && offer.alternatives.some((a) => a.pass)
  const cta = needsDelayFollowup || taxiHelp || mailChange || weatherOnly ? { label: '루티에서 확인하기', to: 'chat' as const }
    : v.stage === 'question' ? null
    : noMeetingRoute ? { label: '이동 방법 자세히 보기', to: 'alternatives' as const }
    : canCompare ? { label: offer.alternatives.some((a) => a.kind === 'flight') ? '항공편과 이동 방법 비교하기' : '숙소까지 가는 방법 보기', to: 'alternatives' as const }
      : v.stage === 'intervene' && offer?.drafts.length ? { label: '보낼 문구 확인하기', to: 'messages' as const }
        : v.stage === 'approved' ? { label: '바뀐 일정 보기', to: 'itinerary' as const } : null // 평소에는 아래 탭과 '전체 보기'로 간다

  return (
    <>
      <div className="fade-in">
        <h1 className="whitespace-pre-line">{title}</h1>
        <p className="sub">{sub}</p>
        {!weatherOnly && hasWeather && <button type="button" onClick={() => go('chat')}
          className="mt-4 flex min-h-13 w-full items-center gap-2.5 rounded-2xl bg-surface px-4 py-2 text-left text-sm font-medium">
          <CloudRain size={19} className="shrink-0 text-[#1d5fb8]" aria-hidden /><span className="min-w-0 flex-1">{weatherLine}</span><ChevronRight size={18} className="text-mute" aria-hidden /></button>}
        <HeroCarousel alerts={alerts} next={nextItem(v.items, now, hero.arrivals, [...adjusting, ...Object.keys(missed)])} status={status} v={hero} base={now} go={go} />

        {mail && <p className="mt-2 text-[13px] text-sub">{mail.flight} · {basis(mail)}</p>}
        <FlightQuestions questions={monitor?.unverified} busy={!!r.busy} onAnswer={answer} />
        {answered && <p role="status" className="box text-sm">{answered}</p>}

        {mailChange?.priority && !marked && <section className="mt-6" aria-label="먼저 할 일">
          <h2 className="mt-0">먼저 할 일</h2>
          <Priority text={mailChange.priority} />
        </section>}
        {monitor && <FlightNotice monitor={monitor} skip={mail ?? notices[0]} items={v.items} />}

        {q && (
          <div className="box">
            <b className="text-base">{q.text}</b>
            <div className="mt-3 flex gap-2">
              {answers.map(({ value, action }) => (
                <button key={String(value)} type="button" disabled={!action} onClick={() => action && r.act(action)}
                  className="btn flex-1">
                  {value ? '있어요' : '없어요'}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="mt-8 flex items-center justify-between gap-2.5">
          <h2 className="m-0">{shown.upcoming ? '다가오는 일정' : '오늘 일정'}<span className="ml-2 text-sm font-normal tracking-normal text-sub">{dayLabel(shown.anchor, v.tz).replace(' · ', ' ')}</span></h2>
          <button type="button" onClick={() => go('itinerary')} className="-mr-1.5 flex min-h-11 shrink-0 items-center text-sm font-medium text-sub">전체 보기<ChevronRight size={17} aria-hidden /></button>
        </div>
        {lines.map((l, k) => <Line key={k} {...l} />)}
        {!lines.length && <p className="sub">{shown.upcoming ? '이날은' : '오늘은'} 일정이 없어요.</p>}

        {v.vendor?.reply && (
          <div className="box">
            <div className="flex items-center justify-between gap-2">
              <b>렌터카 업체가 답했어요</b>
              <small className="text-[13px] text-sub">{hhmm(v.vendor.reply.at, v.tz)}</small>
            </div>
            <p className="mt-1.5 text-sm">“{v.vendor.reply.quote}”</p>
          </div>
        )}

        {r.personalTrip?.chat?.at(-1)?.card?.action?.type === 'move_items' && (
          <button type="button" className="link block" onClick={() => go('chat')}>루티가 찾은 약속의 새 시각 보기 →</button>
        )}
        {offer && offer.drafts.length > 0 && (
          <button type="button" className="link" onClick={() => go('messages')}>{v.chosen?.kind === 'flight' ? '항공사와 동행에게 보낼 문구 보기' : '업체와 약속 상대에게 보낼 문구 보기'} →</button>
        )}
        <Evidence summary="도착 시간은 어떻게 계산했나요?" steps={v.impact?.calc_steps}
          quotes={v.arrivalSource ? [v.arrivalSource] : []} sources={v.sources} />
      </div>
      <BottomBar page="home" go={go} cta={cta && (
        <button type="button" className="primary" onClick={() => go(cta.to)}>{cta.label}</button>
      )} />
    </>
  )
}
