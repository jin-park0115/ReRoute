import { plainAlternative } from '../services/plainText'
import { Circle, CircleCheck } from 'lucide-react'
import { useState } from 'react'
import { airport, rejectionSummary } from '../components/common/labels'
import { BackLink, Badge, BottomBar, Evidence, type PageProps } from '../components/common/ui'
import { FlightBooking } from '../components/flight/FlightBooking'
import { FlightChoice } from '../components/flight/FlightChoice'
import { BudgetCompare } from '../components/alternatives/BudgetCompare'
import { allMissCheckin, altArrival, altCost, altName, altTravelMin, hhmm, minutesBetween, ro, won } from '../services/tripView'

export function AlternativesPage({ r, trip, go, demo }: PageProps) {
  const v = r.view!
  const offer = v.offer
  const passed = offer?.alternatives.filter((a) => a.pass) ?? []
  const excluded = offer?.alternatives.filter((a) => !a.pass) ?? []
  const flights = passed.filter((a) => a.kind === 'flight')
  const ground = passed.filter((a) => a.kind !== 'flight')
  const pending = offer?.proposal?.status === 'pending_approval'
  // "루티가 골라 줘요"(#167): 추천 하나만 먼저 보여 준다. 다른 방법도 펼쳐서 고를 수 있다
  const [all, setAll] = useState(false)
  const onlyBest = pending && !all && passed.length > 1 && r.run?.record.steps.some((s) => s.personalized?.decide_style === 'pick')
  const visible = (a: { id: string }) => !onlyBest || a.id === offer?.recommended
  const [selected, setSelected] = useState(v.chosen?.id ?? passed[0]?.id)
  const pick = passed.find((a) => a.id === selected)
  const hotel = v.items.find((i) => i.type === 'hotel')
  const rental = v.items.some((i) => i.type === 'rental' && i.status !== 'cancelled')
  const exit = v.impact?.new_times.airport_exit
  const hasFlight = offer?.alternatives.some((a) => a.kind === 'flight')

  // 추천안 그대로면 승인, 다른 대안이면 "추천 거절 + 이 대안 선택". 기록에 있는 행동만 누를 수 있다
  // 취향으로 추천이 바뀌면 기록에 없는 거절이 생긴다. 이때는 서버가 처리한다(#167)
  const approval = r.actions.find((a) => a.event.type === 'user_approved')
  const tasteReject = pick && approval && r.run?.record.steps.some((s) => s.personalized)
    ? { runId: r.runId, event: { ...approval.event, event_id: 'TASTE-REJECT', type: 'user_rejected', reason: 'custom', chosen_instead: pick.id } } : undefined
  const action = !pick || !pending ? undefined : pick.id === offer?.recommended
    ? r.actions.find((a) => a.event.type === 'user_approved')
    : r.actions.find((a) => a.event.type === 'user_rejected' && a.event.chosen_instead === pick.id) ?? tasteReject
  // 추천안에 대한 설명이라 다른 방법을 고르거나 결정한 뒤에는 숨긴다
  const why = pending && pick?.id === offer?.recommended ? offer?.why : undefined
  const name = pick ? altName(trip, pick) : ''

  const flightPick = pick?.kind === 'flight'
  const rejectingFlight = hasFlight && !flightPick && v.chosen?.kind === 'flight'
  const rejecting = action?.event.type === 'user_rejected'
  const rejected = offer?.proposal?.status === 'rejected'
  const cta = !pending
    ? <button type="button" className="primary" onClick={() => go('itinerary')}>{offer?.proposal?.status === 'approved' ? '바뀐 일정 보기' : '내 일정 보기'}</button>
    : <button type="button" className="primary" disabled={!action || !!r.busy} onClick={() => action && r.act(action)}>
      {!action ? '지금은 고를 수 없어요'
        : rejecting && rejectingFlight ? `비행기는 그대로, ${ro(name)} 갈래요`
        : rejecting ? `추천 대신 ${ro(name)} 갈래요`
        : flightPick ? `${name}편으로 일정 바꾸기`
          : `${ro(name)} 일정에 넣기`}
    </button>

  return (
    <>
      <div className="fade-in">
        <BackLink onClick={() => go('home')}>홈</BackLink>
        <h1>{hasFlight ? '항공편을 바꿀까요?' : hotel ? '숙소까지 어떻게 갈까요?' : '이동 방법 비교'}</h1>
        {demo && pending && hasFlight && !r.actions.some((a) => a.event.type === 'user_approved') && (
          <p className="box">이 체험에서는 항공편을 바꿀 수 없어요. 아래에서 이동 방법을 골라 주세요.</p>
        )}
        <p className="sub">
          {exit && hasFlight && pending && '지금 항공편이면 '}
          {exit && (!hasFlight || pending) && `${hhmm(exit, v.tz)} ${airport(v.flight?.location)}공항 출발 · `}
          {v.budget != null && `추가 예산 ${won(v.budget)} · `}환승 {v.maxTransfers}회까지
        </p>

        {why && <div className="box"><b>{why.title}</b><p className="sub">{why.detail}</p></div>}
        {!offer && <div className="py-16 text-center"><b className="text-lg">지금은 비교할 이동 방법이 없어요</b><p className="sub">일정이 바뀌면 갈 수 있는 방법을 찾아 드려요.</p></div>}
        {offer && !passed.length && (
          <div className="box">
            <b>조건에 맞는 이동 방법이 없어요</b>
            <p className="sub">{allMissCheckin(offer)
              ? '어떻게 가도 체크인 마감을 넘겨요. 숙소에 늦은 체크인을 문의해 주세요.'
              : '왜 어려운지 아래에서 확인해 주세요.'}</p>
          </div>
        )}

        {hasFlight && (
          <section>
            <h2>다른 항공편</h2>
            {!flights.length && <p className="sub">조건에 맞는 항공편이 없어요. 이유는 아래에서 볼 수 있어요.</p>}
            {flights.filter(visible).map((a) => (
              <FlightChoice key={a.id} option={a} items={v.items} tz={v.tz}
                required={r.run?.entry.options?.must_keep ?? []}
                selected={a.id === selected} recommended={a.id === offer?.recommended}
                pending={pending} select={() => setSelected(a.id)} />
            ))}
            {pick?.booking_card && (pending || (offer?.proposal?.status === 'approved' && v.flight?.vendor_status === 'waiting')) && (
              <FlightBooking key={pick.id} card={pick.booking_card} tz={v.tz} />
            )}
          </section>
        )}
        {hasFlight && ground.some(visible) && <h2>비행기는 그대로 두고 이동</h2>}
        {ground.filter(visible).map((a) => {
          const on = a.id === selected
          const min = altTravelMin(trip, a)
          return (
            <button key={a.id} type="button" aria-pressed={on} disabled={!pending && !on}
              onClick={() => pending && setSelected(a.id)}
              className={`mt-3 w-full rounded-[18px] border-2 p-4 text-left transition-colors duration-200 ${on ? 'border-chosen bg-chosen-bg' : 'border-choice'} disabled:opacity-60`}>
              <div className="flex items-center justify-between gap-2.5">
                <span className="flex items-center gap-2">
                  {on ? <CircleCheck size={20} className="text-chosen" aria-hidden /> : <Circle size={20} className="text-mute" aria-hidden />}
                  {altName(trip, a)}
                </span>
                {a.id === offer?.recommended && <Badge tone="ok">추천</Badge>}
              </div>
              <div className="mt-3 flex items-center justify-between gap-2.5">
                <strong className="text-[21px] tabular-nums">
                  {altArrival(a, v.tz)}
                </strong>
                <span className="tabular-nums">{altCost(a)}</span>
              </div>
              <small className="text-[13px] font-normal text-sub">
                {[min && `${min}분`, a.transfers ? `환승 ${a.transfers}회` : '환승 없음'].filter(Boolean).join(' · ')}
              </small>
            </button>
          )
        })}

        {onlyBest && <button type="button" className="link" onClick={() => setAll(true)}>다른 방법 {passed.length - 1}개도 보기</button>}

        {pick && !why && (hotel?.checkin_until || plainAlternative(pick.reason)) && (
          <div className="box">
            {hotel?.checkin_until && <b>체크인까지 {minutesBetween(pick.arrive, hotel.checkin_until)}분 여유가 있어요</b>}
            <p className="sub empty:hidden">{plainAlternative(pick.reason)}</p>
          </div>
        )}

        {excluded.length > 0 && (
          <details className="fold" open={!passed.length}>
            <summary>어려운 방법 {excluded.length}개</summary>
            <ul className="mt-2 space-y-2">
              {excluded.map((a) => (
                <li key={a.id} className="text-sm">
                  <b>{altName(trip, a)}</b> · {altCost(a)}
                  {a.reason !== altCost(a) && <small className="block text-[13px] text-sub">{plainAlternative(a.reason)}</small>}
                </li>
              ))}
            </ul>
          </details>
        )}
        <Evidence summary={passed.length ? '왜 추천하나요?' : '어떻게 계산했나요?'} steps={v.impact?.calc_steps} quotes={offer?.citations} sources={v.sources} />
        <BudgetCompare r={r} trip={trip} />
        {passed.length > 0 && <p className="sub mt-4">
          {rejected ? `추천 대신 다른 방법을 골랐어요. ${rejectionSummary(v)}`
            : rejecting && rejectingFlight ? `비행기는 그대로 두고 ${name}에 맞춰 보낼 문구를 준비해요. 앱이 대신 보내지는 않아요.`
            : rejecting ? '이 방법을 더 좋아한다고 기억할게요. 일정과 예약은 바뀌지 않아요.'
            : pending && !action ? '다른 이동 방법을 골라 주세요.'
            : flightPick ? '항공사에 보낼 문의는 ‘보낼 문구’에 있어요.'
            : pending ? `내 일정만 바뀌어요. 예약 변경과 연락은 직접 해 주세요.`
            : `이동 계획이 정해졌어요. ${rental ? '렌터카 업체와 ' : ''}약속 상대에게 보낼 문구를 확인해 주세요.`}
        </p>}
      </div>
      <BottomBar page="home" go={go} cta={offer && passed.length ? (
        <>
          {cta}
          {pending && flightPick && action && !rejecting && <p className="mt-2 text-center text-[13px] text-sub">내 일정만 바뀌어요. 항공권은 항공사에서 직접 바꿔 주세요.</p>}
        </>
      ) : offer?.drafts.some((d) => d.kind === 'vendor_request') ? (
        <button type="button" className="primary" onClick={() => go('messages')}>렌터카 업체에 보낼 문구 보기</button>
      ) : undefined} />
    </>
  )
}
