import { MapPin, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { FlightBooking } from '../components/flight/FlightBooking'
import { airport, iconFor, VENDOR } from '../components/common/labels'
import { BottomBar, Line, type LineProps, type PageProps } from '../components/common/ui'
import { API_URL, ApiError, deleteItem } from '../services/api'
import { allMissCheckin, altCost, altName, altTravelMin, dayKey, dayLabel, delayWarning, hhmm, minutesBetween, won } from '../services/tripView'

type Row = LineProps & { at: string; key: string }

export function ItineraryPage({ r, trip, go, demo, toast }: PageProps & { toast: (t: string) => void }) {
  const [asking, setAsking] = useState<string | null>(null) // 지울지 묻는 일정
  const [deleting, setDeleting] = useState(false)
  const canDelete = !!API_URL && !demo && !r.personalTrip?.expires_at
  const remove = async (id: string) => {
    setDeleting(true)
    try {
      if (!r.personalTrip) await r.openChat()
      const res = await deleteItem(id)
      toast(r.sync(res.trip) ? res.message : `${res.message} 지금 보는 화면에는 아직 남아 있어요.`)
      setAsking(null)
    } catch (e) {
      toast(e instanceof ApiError && e.status === 400 ? e.message : '지우지 못했어요. 잠시 뒤 다시 시도해 주세요.')
    } finally {
      setDeleting(false)
    }
  }
  const v = r.view!
  const tz = v.tz
  const t = v.impact?.new_times ?? {}
  const c = v.chosen
  const offer = v.offer
  const missedCheckin = allMissCheckin(offer)
  const status = offer?.proposal?.status
  const hotel = v.items.find((i) => i.type === 'hotel')
  const base = v.flight?.arrive ?? ''
  const old = (iso: string) => <s className="font-normal text-sub">{hhmm(iso, tz)}</s>
  const appliedFlight = status === 'approved' && c?.kind === 'flight'
  const rows: Row[] = []

  for (const i of v.items) {
    const risk = v.openRisks.includes(i.id)
    const icon = iconFor(i.type)
    const warning = delayWarning(v, i)
    const at = i.at ?? i.pickup_at ?? i.checkin_until
    const deleteAction = canDelete && i.type === 'appointment' && (
      <button type="button" aria-label={i.name + ' 지우기'} onClick={() => setAsking(i.id)}
        className="-mr-2.5 grid size-11 flex-none place-items-center rounded-full text-mute"><Trash2 size={18} aria-hidden /></button>
    )
    if (warning && at) {
      rows.push({
        key: i.id, at, icon, time: hhmm(at, tz), title: i.type === 'hotel' ? i.name + ' 체크인 마감' : i.name,
        detail: warning === '이동 시간 확인 필요' ? i.location : '루티에서 다음 조치를 확인해 주세요.',
        badge: { text: warning, tone: 'warn' },
        action: deleteAction,
      })
    } else if (i.type === 'flight' && i.arrive) {
      if (appliedFlight && c.depart && c.airport_arrive && i.flight === c.flight) {
        rows.push({ key: i.id + '-depart', at: c.depart, icon, time: hhmm(c.depart, tz),
          title: `${c.flight} 출발`, detail: i.vendor_status === 'confirmed' ? '항공사 변경 확인' : '항공권 변경 여부 확인 필요' })
        rows.push({ key: i.id, at: c.airport_arrive, icon, time: hhmm(c.airport_arrive, tz),
          title: `${c.flight} · ${airport(i.location)}공항 도착`,
          detail: t.airport_exit && `수하물 찾고 ${hhmm(t.airport_exit, tz)} 공항 출발` })
        continue
      }
      const now = v.arrival ?? i.arrive
      rows.push({ // 정렬은 원래 도착 기준: 항공편이 하루의 첫 줄
        key: i.id, at: i.arrive, icon, title: `${airport(i.location)}공항 도착`,
        time: now !== i.arrive ? <>{old(i.arrive)} {hhmm(now, tz)}</> : hhmm(now, tz),
        detail: t.airport_exit ? `수하물 찾고 ${hhmm(t.airport_exit, tz)} 공항 출발` : `${i.flight}`,
      })
    } else if (i.type === 'rental' && i.pickup_at) {
      const moved = t[i.id] && (risk || i.vendor_status) && i.status !== 'rescheduled'
      if (moved) {
        // 원래 픽업은 지우고, 다음 날 요청 시각을 새 줄로
        rows.push({ key: i.id + '-old', at: i.pickup_at, icon, muted: true, time: old(i.pickup_at), title: '렌터카 픽업', detail: `${i.closes} 마감이라 오늘 인수가 어려워요` })
      }
      const at = moved ? t[i.id] : appliedFlight && t.rental_counter ? t.rental_counter : i.pickup_at
      const vs = i.vendor_status
      rows.push({
        key: i.id, at, icon, time: hhmm(at, tz),
        title: appliedFlight && !moved && t.rental_counter ? '렌터카 카운터 도착 예상' : `렌터카 픽업${moved ? ' 희망' : ''}`,
        detail: vs === 'waiting' ? `${i.reply_deadline ? hhmm(i.reply_deadline, tz) + '까지 ' : ''}업체 회신 대기`
          : vs === 'confirmed' ? `${i.name} · 업체가 확인했어요`
            : vs === 'declined' || vs === 'timeout' ? '다른 방법을 정해야 해요'
              : moved ? '업체에 시간과 추가 비용 문의 필요'
                : appliedFlight && t.pickup_done ? `${i.name} · ${hhmm(t.pickup_done, tz)} 인수 완료 예상` : `${i.name} · ${i.closes ? `${i.closes} 마감` : '마감 시각 확인 필요'}`,
        badge: vs && vs !== 'not_requested' ? VENDOR[vs] : moved ? { text: '미확정', tone: 'neutral' } : undefined,
      })
    } else if (i.type === 'appointment' && i.status === 'cancelled') {
      continue // 지운 일정
    } else if (i.type === 'appointment' && i.at) {
      rows.push({ key: i.id, at: i.at, icon, time: hhmm(i.at, tz), title: i.name,
        detail: risk ? '새 시간 정하기 · 약속 상대에게 연락' : i.location ?? '장소 미정',
        badge: risk ? { text: '연락 필요', tone: 'warn' } : i.chat_edited && !i.added_by ? { text: '루티가 변경', tone: 'neutral' } : undefined,
        action: deleteAction })
    } else if (i.type === 'hotel' && i.checkin_until) {
      const late = offer && v.impact?.at_risk.includes(i.id)
      if (appliedFlight && c.kept?.some((id) => v.items.find((item) => item.id === id)?.type === 'rental')) {
        // 차량 인수 경로와 공항에서 택시로 직행하는 경로는 하나의 일정처럼 이어 붙이지 않는다.
        rows.push({ key: i.id, at: i.checkin_until, icon, time: hhmm(i.checkin_until, tz), title: `${i.name} 체크인 마감`,
          detail: `차량 인수 후 이동 시간 확인 필요 · 공항에서 택시 직행 시 ${hhmm(c.arrive, tz)} 도착 예상` })
      } else if (c) {
        rows.push({ key: i.id, at: c.arrive, icon, time: hhmm(c.arrive, tz), title: `${i.name} 도착 예상`,
          detail: `${c.kind === 'flight' ? '공항에서 택시 직행 시 · ' : ''}${hhmm(i.checkin_until, tz)} 체크인 마감`,
          badge: { text: `${minutesBetween(c.arrive, i.checkin_until)}분 여유`, tone: 'ok' } })
      } else {
        rows.push({ key: i.id, at: i.checkin_until, icon, time: hhmm(i.checkin_until, tz), title: `${i.name} 체크인 마감`,
          detail: missedCheckin ? '마감 전에 도착할 이동 방법이 없어요' : late ? '체크인 시간을 확인해 주세요' : '체크인 가능',
          badge: late ? { text: '마감 초과 위험', tone: 'warn' } : undefined })
      }
    } else if (i.at) {
      rows.push({ key: i.id, at: i.at, icon, time: hhmm(i.at, tz), title: i.name ?? i.type })
    }
  }
  if (c && c.kind !== 'flight' && t.airport_exit) {
    const min = altTravelMin(trip, c.id)
    rows.push({ key: 'move', at: t.airport_exit, icon: MapPin, time: hhmm(t.airport_exit, tz), title: `공항 출발 · ${altName(trip, c)}`,
      detail: [min && `${min}분`, c.transfers ? `환승 ${c.transfers}회` : '환승 없음', won(c.cost)].filter(Boolean).join(' · ') })
  }

  rows.sort((a, b) => Date.parse(a.at) - Date.parse(b.at))
  const days = [...new Set(rows.map((x) => dayKey(x.at, tz)))]
  const plan = status === 'approved' ? '변경한 이동 계획' : status === 'rejected' ? '직접 고른 이동 계획'
    : status === 'pending_approval' ? '추천 일정 미리보기' : '예약한 일정'

  return (
    <>
      <div className="fade-in">
        <h1>{r.personalTrip?.scenario_id === 'custom' && r.personalTrip.label
          ? r.personalTrip.label : airport(v.flight?.location) + ' 여행 첫날'}</h1>
        <p className="sub">{base && dayLabel(base, tz) + ' · '}{plan}</p>
        {!days.length && <p className="box">아직 일정이 없어요. 루티에게 “내일 오후 3시 카페 약속 추가해 줘”처럼 말해 보세요.</p>}

        {offer && hotel && (
          <div className="box">
            <small className="text-[13px] text-sub">{c?.kind === 'flight' ? '대체 항공편' : `${airport(v.flight?.location)}공항　→　${hotel.name}`}</small>
            {c ? (
              <>
                <h2 className="mt-1.5 mb-1.5">{altName(trip, c)} · {altCost(c)}</h2>
                <p className="sub">{appliedFlight ? (v.flight?.vendor_status === 'confirmed' ? '항공사가 변경을 확인했어요.' : '앱 일정에만 반영했어요. 항공권 변경은 항공사에 직접 해 주세요.')
                  : status === 'approved' ? '승인 완료 · 앱 일정에 반영했어요.'
                  : status === 'rejected' ? '추천 대신 직접 고른 방법이에요.'
                    : c.kind === 'flight' ? '아직 승인 전이에요. 예산에는 항공편 변경 비용만 반영했어요.'
                    : `아직 승인 전이에요. 추가 예산 ${won(v.budget ?? 0)} 이내예요.`}</p>
              </>
            ) : (
              <>
                <h2 className="mt-1.5 mb-1.5">조건에 맞는 이동 방법이 없어요</h2>
                <p className="sub">{missedCheckin ? '숙소에 늦은 체크인을 문의해 주세요.' : '이동 방법 비교에서 제외 이유를 확인해 주세요.'}</p>
              </>
            )}
            {c?.kind === 'flight' && !!c.unconfirmed?.length && (
              <p className="sub">확인 필요 · {c.unconfirmed.map((id) => v.items.find((i) => i.id === id)?.name ?? id).join(', ')}</p>
            )}
            <button type="button" className="link" onClick={() => go('alternatives')}>
              이동 방법 {status === 'pending_approval' ? '선택' : '비교 보기'} →
            </button>
          </div>
        )}

        {appliedFlight && c.booking_card && v.flight?.vendor_status === 'waiting' && (
          <FlightBooking card={c.booking_card} tz={tz} />
        )}

        {days.map((d, n) => (
          <section key={d}>
            <h2>{n === 0 ? '오늘' : n === 1 ? '내일' : ''} · {dayLabel(rows.find((x) => dayKey(x.at, tz) === d)!.at, tz).split(' · ')[0]}</h2>
            {rows.filter((x) => dayKey(x.at, tz) === d).map(({ key, at: _at, ...l }) => asking === key ? (
              <div key={key} role="group" aria-label="일정 지우기" className="flex items-center gap-2 border-b border-line py-[15px]">
                <b className="min-w-0 flex-1 truncate">{l.title} 일정을 지울까요?</b>
                <button type="button" disabled={deleting} onClick={() => setAsking(null)} className="min-h-11 rounded-xl border border-field px-3.5 text-sm">취소</button>
                <button type="button" disabled={deleting} onClick={() => remove(key)} className="min-h-11 rounded-xl bg-primary px-3.5 text-sm text-white disabled:opacity-45">지우기</button>
              </div>
            ) : <Line key={key} {...l} />)}
          </section>
        ))}
        {canDelete && <p className="sub mt-4">항공·숙소·렌터카·입장권은 실제 예약이라 여기서 지울 수 없어요. 취소는 예약한 곳에서 해 주세요.</p>}
        {c?.kind !== 'flight' && <p className="sub mt-4">앱 일정에만 반영돼요. 차량 예약 변경과 메시지 발송은 직접 진행해 주세요.</p>}
      </div>
      <BottomBar page="itinerary" go={go} cta={offer?.drafts.length ? (
        <button type="button" className="primary" onClick={() => go('messages')}>연락 초안 확인하기　→</button>
      ) : undefined} />
    </>
  )
}
