import { CalendarPlus, MapPin, Plus, Trash2 } from 'lucide-react'
import { plainWarning } from '../services/plainText'
import { useEffect, useRef, useState } from 'react'
import { FlightBooking } from '../components/flight/FlightBooking'
import { flightNotices, flightStatus } from '../components/bookings/GmailNotice'
import { airport, itemKind, VENDOR, rejectionSummary } from '../components/common/labels'
import { PlaceSearch } from '../components/common/PlaceSearch'
import { BottomBar, WaitButton, type LineProps, type PageProps } from '../components/common/ui'
import { DayMap, MAP_MAX, type MapProps, type Pin } from '../components/itinerary/DayMap'
import { continuousRoads, roadGroups } from '../components/itinerary/continuousRoads'
import { groundRoute } from '../components/itinerary/groundRoute'
import { MapLocations, useMapLocations } from '../components/itinerary/MapLocations'
import { RouteMap } from '../components/itinerary/RouteMap'
import { TimeGrid } from '../components/itinerary/TimeGrid'
import { AIRPORTS, placePoint } from '../services/places'
import { Timeline, dayNo, type TimelineDay, type TimelineRow } from '../components/itinerary/Timeline'
import { missedItems, needsNewTime } from '../services/alerts'
import { API_URL, ApiError, deleteItem, roadPaths, setItemPlace, type RoadLeg, type Spot } from '../services/api'
import { allMissCheckin, altCost, altName, altTravelMin, dayKey, dayLabel, delayWarning, hhmm, minutesBetween, won } from '../services/tripView'
import type { Item } from '../types/records'
import { KINDS } from './AddItemPage'

const NO_PLACE = '장소를 아직 안 정했어요'
/** 약속의 장소 줄. 직접 찾은 곳은 이름도 함께 보이고, 제목과 같은 말은 되풀이하지 않는다.
 *  다시 연 여행에는 카카오 장소 ID만 남는다. 다시 찾지 못했으면 카카오맵이나 찾은 말로 확인하게 한다 */
export function placeDetail(i: Item) {
  if (i.location) return [...new Set([i.kakao?.location === i.location ? i.kakao.name : '', i.location])].filter((x) => x && x !== i.name).join(' · ') || undefined
  if (placePoint(i)) return '지도에서 위치 보기'
  if (/^KAKAO-\d+$/.test(i.place_id ?? ''))
    return <a className="link" target="_blank" rel="noopener noreferrer" href={`https://place.map.kakao.com/${i.place_id!.slice(6)}`}>카카오맵에서 장소 보기 ↗</a>
  return i.place_query ?? NO_PLACE
}

/** 장소 칸에 미리 써 둘 말. '맛집'처럼 종류만 적은 이름은 찾아도 소용이 없어 비워 둔다 */
const placeWords = (i?: Item) => i?.place_query ?? (i?.place_id || KINDS.some((k) => k.label === i?.name) ? '' : i?.name ?? '')

type Row = LineProps & { at: string; key: string; delayed?: boolean }


/** 내 일정 제목. 여행 목록 이름("제주 RR901 · 2026.12.21")의 저장 날짜는 빼고,
 *  자동으로 붙은 편명 이름이면 '도시 여행'으로. 사용자가 지은 이름은 그대로 */
export function tripTitle(label: string | null | undefined, flight: string | undefined, city: string) {
  const name = label?.split(' · ')[0]?.trim()
  return name && !(flight && name.includes(flight)) ? name : `${city || '내'} 여행`
}

/** 여행 날짜: 하루면 "1월 15일(금)", 여러 날이면 "1월 15일(금) – 1월 16일(토)" */
export function tripDates(first: string, last: string, tz: string) {
  const short = (iso: string) => { const [md, weekday] = dayLabel(iso, tz).split(' · '); return `${md}(${weekday?.[0] ?? ''})` }
  return dayKey(first, tz) === dayKey(last, tz) ? short(first) : `${short(first)} – ${short(last)}`
}

export function selectDay(days: TimelineDay[], key: string | null) {
  return days.find((day) => day.key === key) ?? days[0]
}

const OUT = '-out' // '숙소에서 출발' 줄의 key: 숙소 ID + OUT

/** 그날 아침 떠나는 숙소. 전날 체크인한 곳만 본다(며칠 더 묵는지는 모른다).
 *  그날 첫 일정이 비행기이거나 그 숙소에 그날 도착하면 거기서 자지 않은 것이다 */
export function morningHotel(items: Item[], day: TimelineDay, tz: string) {
  const first = day.rows.find((x) => !x.muted)?.key
  const next = items.find((i) => first === i.id || first?.startsWith(i.id + '-'))
  if (!next || next.type === 'flight') return
  const before = new Date(Date.parse(day.key) - 86_400_000).toISOString().slice(0, 10)
  return items.find((i) => i.type === 'hotel' && i.status !== 'cancelled' && i.checkin_until
    && dayKey(i.checkin_until, tz) === before && !day.rows.some((x) => x.key === i.id))
}

export function ItineraryPage({ r, trip, go, demo, toast, onAdd }: PageProps & { toast: (t: string) => void; onAdd?: () => void }) {
  const [asking, setAsking] = useState<string | null>(null) // 지울지 묻는 일정
  const [focus, setFocus] = useState<string | null>(null) // 시간표 번호를 눌러 지도에서 가까이 볼 일정
  const toMap = (key: string) => {
    setFocus(key)
    setLift(0)
    document.getElementById('day-map')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
  const [placing, setPlacing] = useState<{ id: string; spot?: Spot } | null>(null) // 장소를 정하는 일정
  const [saving, setSaving] = useState(false)
  const [selectedKey, setSelectedKey] = useState<string | null>(null) // 지도와 목록에 보일 날
  const [grid, setGrid] = useState(false) // 전체 시간표(지도·시트 없이 격자만)
  const openRow = (row: TimelineRow) => { // 시간표 블록을 누르면 그날 목록에서 그 일정으로
    setSelectedKey(dayKey(row.at, tz))
    setGrid(false)
    goRow(row.key, 50)
  }
  // 그 일정 카드로 내려가 잠깐 반짝인다
  const goRow = (key: string, wait: number) => setTimeout(() => {
    const el = document.getElementById(`row-${key}`)
    el?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el?.animate([{ backgroundColor: 'rgb(139 127 214 / 0.18)' }, { backgroundColor: 'transparent' }], { duration: 1400, easing: 'ease-out' })
  }, wait)
  const sheet = useRef<HTMLDivElement>(null)
  const [range, setRange] = useState({ up: 60, down: MAP_MAX - 260 })
  const measure = () => {
    const el = sheet.current
    if (!el) return range
    const top0 = el.getBoundingClientRect().top + lift // lift 0일 때 시트 윗변
    const bar = document.querySelector('header')?.getBoundingClientRect().bottom ?? 0
    const next = {
      up: Math.max(0, Math.min(260 - 80, Math.round(top0 - bar))), // 끝까지 올리면 지도는 80px만 남긴다
      down: Math.max(0, Math.min(MAP_MAX - 260, Math.round(window.innerHeight - 150 - top0))), // 아래 탭바 위로 시트 손잡이가 보이게
    }
    setRange(next)
    return next
  }
  const [lift, setLift] = useState(0)
  const [dragging, setDragging] = useState(false)
  const drag = useRef<{ y: number; from: number; moved: boolean; up: number; down: number; last: number; at: number; v: number } | null>(null)
  const [dir, setDir] = useState(1) // 손잡이를 누를 때 갈 쪽: 1 목록 올리기, -1 지도 펼치기
  // 세 높이(지도 크게 · 기본 · 목록 크게). 누를 때마다 한 칸씩, 끝에 닿으면 반대로
  const step = (from: number, r: { up: number; down: number }) => {
    const stops = [-r.down, 0, r.up]
    const i = stops.reduce((a, b, k) => (Math.abs(b - from) < Math.abs(stops[a] - from) ? k : a), 0)
    const d = i + dir < 0 || i + dir > 2 ? -dir : dir
    setDir(i + 2 * d < 0 || i + 2 * d > 2 ? -d : d)
    setLift(stops[i + d])
  }
  const onDown = (e: React.PointerEvent) => {
    e.currentTarget.setPointerCapture(e.pointerId)
    e.preventDefault() // 끄는 동안 글자가 선택되지 않게
    window.getSelection()?.removeAllRanges()
    drag.current = { y: e.clientY, from: lift, moved: false, last: e.clientY, at: e.timeStamp, v: 0, ...measure() }
    setDragging(true)
  }
  const onMove = (e: React.PointerEvent) => {
    const d = drag.current
    if (!d) return
    const dy = e.clientY - d.y
    if (Math.abs(dy) > 4) d.moved = true
    d.v = (e.clientY - d.last) / Math.max(1, e.timeStamp - d.at) // 손을 뗄 때 튕긴 속도(px/ms, 아래가 +)
    d.last = e.clientY
    d.at = e.timeStamp
    const raw = d.from - dy // 끝을 넘으면 30%만 따라온다
    if (d.moved) setLift(raw > d.up ? d.up + (raw - d.up) * 0.3 : raw < -d.down ? -d.down + (raw + d.down) * 0.3 : raw)
  }
  const onUp = () => {
    const d = drag.current
    drag.current = null
    setDragging(false)
    if (!d) return
    if (!d.moved) return step(d.from, d)
    setLift((l) => { // 놓은 자리 + 튕긴 속도로 갈 높이를 고른다
      const aim = l - d.v * 180
      return [-d.down, 0, d.up].reduce((a, b) => (Math.abs(b - aim) < Math.abs(a - aim) ? b : a))
    })
  }
  const canDelete = !!API_URL && !demo && !r.personalTrip?.expires_at
  const change = async (request: () => ReturnType<typeof deleteItem>, failed: string) => {
    setSaving(true)
    try {
      if (!r.personalTrip) await r.openChat()
      const res = await request()
      toast(r.sync(res.trip) ? res.message : `${res.message} 지금 보는 화면에는 아직 반영되지 않았어요.`)
      setAsking(null)
      setPlacing(null)
    } catch (e) {
      toast(e instanceof ApiError && e.status === 400 ? e.message : `${failed} 잠시 뒤 다시 시도해 주세요.`)
    } finally {
      setSaving(false)
    }
  }
  const v = r.view!
  const tz = v.tz
  const offer = v.offer?.proposal?.status === 'expired' ? null : v.offer
  const ride = !offer || offer.proposal?.proposal_id === v.ride?.proposal_id ? v.ride : undefined
  const t: Record<string, string> = { ...v.impact?.new_times, ...ride?.pickup, ...(ride && { airport_exit: ride.depart }) }
  const c = v.chosen ?? (ride && !v.offer ? {
    id: ride.alternative_id, name: ride.name, cost: ride.cost, transfers: ride.transfers, arrive: ride.arrive,
    pass: true, reason: '', kind: 'ground' as const,
  } : null)
  const missedCheckin = allMissCheckin(offer)
  const status = offer?.proposal?.status ?? (ride ? 'approved' : undefined)
  const hotel = v.items.find((i) => i.type === 'hotel' && i.status !== 'cancelled')
  const old = (iso: string) => <s className="font-normal text-sub">{hhmm(iso, tz)}</s>
  const appliedFlight = status === 'approved' && c?.kind === 'flight'
  // 미승인 추천은 상단 비교에만 남기고 목록·시간표에는 승인된 경로만 넣는다.
  const applied = status === 'approved' ? c : null
  const meetings = v.items.filter(i => i.type === 'appointment' && i.status !== 'cancelled' && i.at && ride?.meeting_ids.includes(i.id))
  const rows: Row[] = []
  const monitor = r.personalTrip?.gmail_monitor
  const notice = monitor?.notice
  const notices = flightNotices(monitor)
  // 새 도착보다 먼저 잡혀 있던 일정. 새 시각은 업체·상대와 정해야 하니 원래 시각에 취소선만 긋는다
  const missed = missedItems(v.items, v.arrivals)
  const unchecked = needsNewTime(v.items, missed, !!v.impact, notice?.after)

  for (const i of v.items) {
    if (i.status === 'cancelled') continue
    const risk = v.openRisks.includes(i.id)
    const late = unchecked.includes(i.id)
    const icon = itemKind(i.type, i.name, i.place_category).icon
    const warning = delayWarning(v, i)
    const mailWarning = notice?.warnings?.[i.id]
    const at = i.at ?? i.pickup_at ?? i.checkin_until
    const deleteAction = canDelete && i.type === 'appointment' && (
      <button type="button" aria-label={i.name + ' 지우기'} onClick={() => setAsking(i.id)}
        className="-mr-2.5 grid size-11 flex-none place-items-center rounded-full text-mute" title="지우기"><Trash2 size={18} aria-hidden /></button>
    )
    if ((warning || mailWarning) && at) {
      rows.push({
        key: i.id, at, icon, time: late ? old(at) : hhmm(at, tz), title: i.type === 'hotel' ? i.name + ' 체크인 마감' : i.name,
        detail: (mailWarning && plainWarning(mailWarning)) ?? (warning === '이동 시간 확인 필요' ? i.location : '어떻게 할지 루티에게 물어보세요'),
        badge: { text: warning ?? '확인 필요', tone: 'warn' },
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
      const matching = notices.find(n => n.flight_id ? n.flight_id === i.id : n.flight === i.flight)
      const flightInfo = (!notice || matching) && flightStatus(monitor, matching)
      const now = flightInfo ? i.arrive : matching?.after || v.arrivals[i.id] || i.arrive
      const exit = (i.id in t || (ride && i.id === v.flight?.id)) && t.airport_exit // 이동 계산은 늦어진 편 것이다
      rows.push({
        key: i.id, at: now, delayed: now !== i.arrive, icon, title: `${airport(i.location)}공항 도착`,
        badge: !flightInfo ? undefined : monitor?.checking && !matching ? { text: '확인 중', tone: 'neutral' } : { text: '확인 필요', tone: 'warn' },
        time: now !== i.arrive ? <>{old(i.arrive)} {hhmm(now, tz)}</> : hhmm(now, tz),
        detail: flightInfo ? `${flightInfo} · 예약한 시각 기준` : exit ? `수하물 찾고 ${hhmm(exit, tz)} 공항 출발` : `${i.flight}`,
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
        key: i.id, at, icon, time: late ? old(at) : hhmm(at, tz),
        title: appliedFlight && !moved && t.rental_counter ? '렌터카 카운터 도착 예상' : `렌터카 픽업${moved ? ' 희망' : ''}`,
        detail: vs === 'waiting' ? `${i.reply_deadline ? hhmm(i.reply_deadline, tz) + '까지 ' : ''}업체 회신 대기`
          : vs === 'confirmed' ? `${i.name} · ${late ? '확정한 시각보다 늦게 도착해요' : '업체가 확인했어요'}`
            : vs === 'declined' || vs === 'timeout' ? '다른 방법을 정해야 해요'
              : moved ? '업체에 시간과 추가 비용 문의 필요'
                : appliedFlight && t.pickup_done ? `${i.name} · ${hhmm(t.pickup_done, tz)} 인수 완료 예상` : `${i.name} · ${i.closes ? `${i.closes} 마감` : '마감 시각 확인 필요'}`,
        badge: late ? { text: '변경 필요', tone: 'warn' } : vs && vs !== 'not_requested' ? VENDOR[vs] : moved ? { text: '미확정', tone: 'neutral' } : undefined,
      })
    } else if (i.type === 'appointment' && i.at) {
      rows.push({ key: i.id, at: i.at, icon, time: late ? old(i.at) : hhmm(i.at, tz), title: i.name,
        detail: risk ? '새 시간 정하기 · 약속 상대에게 연락' : placeDetail(i),
        badge: risk || late ? { text: '연락 필요', tone: 'warn' } : i.schedule_change ? { text: i.schedule_change, tone: 'neutral' }
          : i.chat_edited && !i.added_by ? { text: '루티가 변경', tone: 'neutral' } : undefined,
        action: deleteAction })
    } else if (i.type === 'hotel' && i.checkin_until) {
      const over = late || (offer && v.impact?.at_risk.includes(i.id))
      if (appliedFlight && c.kept?.some((id) => v.items.find((item) => item.id === id)?.type === 'rental')) {
        // 차량 인수 경로와 공항에서 택시로 직행하는 경로는 하나의 일정처럼 이어 붙이지 않는다.
        rows.push({ key: i.id, at: i.checkin_until, icon, time: hhmm(i.checkin_until, tz), title: `${i.name} 체크인 마감`,
          detail: `차량 인수 후 이동 시간 확인 필요 · 공항에서 택시 직행 시 ${hhmm(c.arrive, tz)} 도착 예상` })
      } else if (applied && i.id === (ride?.hotel_id ?? hotel?.id)) {
        const margin = minutesBetween(applied.arrive, i.checkin_until)
        rows.push({ key: i.id, at: applied.arrive, icon, time: hhmm(applied.arrive, tz), title: `${i.name} 도착 예상`,
          detail: `${applied.kind === 'flight' ? '공항에서 택시 직행 시 · ' : ''}${hhmm(i.checkin_until, tz)} 체크인 마감`,
          badge: margin < 0 ? { text: '마감 초과', tone: 'warn' } : { text: `마감까지 ${margin}분`, tone: 'ok' } })
      } else {
        rows.push({ key: i.id, at: i.checkin_until, icon, time: hhmm(i.checkin_until, tz), title: `${i.name} 체크인 마감`,
          detail: missedCheckin ? '마감 전에 도착할 이동 방법이 없어요' : over ? '체크인 시간을 확인해 주세요' : `${hhmm(i.checkin_until, tz)}까지 들어가야 해요`,
          badge: over ? { text: '마감 초과 위험', tone: 'warn' } : undefined })
      }
    } else if (i.at) {
      rows.push({ key: i.id, at: i.at, icon, time: late ? old(i.at) : hhmm(i.at, tz), title: i.name ?? i.type,
        badge: late ? { text: '변경 필요', tone: 'warn' } : undefined })
    }
  }
  if (applied && applied.kind !== 'flight' && t.airport_exit) {
    const min = ride ? minutesBetween(ride.depart, ride.arrive) : altTravelMin(trip, applied)
    rows.push({ key: 'move', at: t.airport_exit, icon: MapPin, time: hhmm(t.airport_exit, tz), title: `공항 출발 · ${altName(trip, applied)}`,
      detail: [min && `${min}분`, applied.transfers ? `환승 ${applied.transfers}회` : '환승 없음', altCost(applied)].filter(Boolean).join(' · ') })
  }

  const itemOf = (key: string) => v.items.find((i) => key === i.id || key.startsWith(i.id + '-'))
  // 비행기가 와야 갈 수 있으니, 도착 전에 잡혀 있던 같은 날 일정은 도착 줄 바로 뒤에 원래 순서대로 둔다
  const waits = (x: Row) => {
    const flight = missed[itemOf(x.key)?.id ?? '']
    return flight && Date.parse(x.at) < Date.parse(flight) && dayKey(x.at, tz) === dayKey(flight, tz) ? flight : undefined
  }
  const order = (x: Row) => Date.parse(waits(x) ?? x.at)
  rows.sort((a, b) => order(a) - order(b) || +!!waits(a) - +!!waits(b) || Date.parse(a.at) - Date.parse(b.at))
  // 카드 둘째 줄의 분류: 항목 종류(약속은 이름으로 식당·카페 등), 공항→숙소 이동 줄은 '이동'
  const timeline: TimelineRow[] = rows.map((x) => {
    const item = itemOf(x.key)
    return { ...x, category: x.key === 'move' ? '이동' : item ? itemKind(item.type, item.name, item.place_category).category : '일정' }
  })
  const [clock, setClock] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 60000)
    return () => window.clearInterval(timer)
  }, [])
  const reference = (demo ? r.run?.record.steps[Math.max(0, r.pos - 1)]?.event.occurred_at : undefined)
    ?? (r.weather?.linked ? r.weather.data?.now : undefined) ?? new Date(clock).toISOString()
  const now = Date.parse(reference)
  const nextKey = timeline.find(row => !row.muted && Date.parse(row.at) >= now)?.key
  const today = dayKey(reference, tz)
  const tomorrow = new Date(Date.parse(today) + 86_400_000).toISOString().slice(0, 10)
  const days: TimelineDay[] = [...new Set(rows.map((x) => dayKey(x.at, tz)))].map((d) => {
    const dayRows = timeline.filter((x) => dayKey(x.at, tz) === d)
    const [md, weekday] = dayLabel(dayRows[0].at, tz).split(' · ')
    const [month, day] = md.match(/\d+/g) ?? []
    return { key: d, date: `${month}.${day} ${weekday?.[0] ?? ''}`, // 5.24 월
      label: d === today ? '오늘' : d === tomorrow ? '내일' : '', rows: dayRows }
  })
  const picked = selectDay(days, selectedKey)
  if (selectedKey !== (picked?.key ?? null)) setSelectedKey(picked?.key ?? null)
  const dayNumber = picked ? dayNo(days, picked) : 0
  // 둘째 날은 전날 묵은 숙소에서 나선다. 출발 시각은 아래에서 도로 시간을 알 때만 적는다
  const stay = picked && morningHotel(v.items, picked, tz)
  const day: TimelineDay | undefined = picked && stay ? { ...picked, rows: [{
    key: stay.id + OUT, at: picked.rows[0].at, icon: itemKind('hotel').icon, category: '숙소', time: '', title: '숙소에서 출발', detail: stay.name,
  }, ...picked.rows] } : picked
  const mapTrip = canDelete && !grid && r.personalTrip?.scenario_id === 'custom' ? r.personalTrip.instance_id : undefined
  const missing = v.items.filter(i => i.type !== 'flight' && i.status !== 'cancelled' && !placePoint(i)
    && day?.rows.some(row => !row.muted && (row.key === i.id || row.key === i.id + OUT)))
  const locating = !!mapTrip && missing.length > 0
  const lookup = useMapLocations(mapTrip, day?.key, missing)
  // 지도에만 쓸 사본이다. 일정·택시 견적·경로 요청에 실시간 좌표를 넘기지 않는다.
  const mapItems = v.items.map(i => lookup.picked[i.id] ? { ...i, place_coords: lookup.picked[i.id].point } : i)
  const pins: Pin[] = (day?.rows ?? []).flatMap((x, k) => {
    if (x.muted || x.key === 'move') return []
    const item = mapItems.find((i) => x.key === i.id || x.key === i.id + OUT) ?? v.items.find((i) => x.key === i.id + '-depart')
    const ll = item?.type === 'flight' ? AIRPORTS[(x.key === item.id + '-depart' ? c?.booking_card?.origin : item.location) ?? ''] : placePoint(item)
    if (!ll) return []
    return [{ n: k + 1, key: x.key, label: typeof x.title === 'string' ? x.title : '', lat: ll[0], lng: ll[1], tone: x.delayed || x.badge?.tone === 'warn' ? 'warn' as const : undefined }]
  })
  // 일정 사이 선은 실제 도로 경로. 서버가 길을 못 찾은 구간은 선을 긋지 않는다
  const knownPins = pins.filter(p => !lookup.picked[itemOf(p.key)?.id ?? p.key]).slice(0, 12)
  const pathKey = JSON.stringify(roadGroups(knownPins))
  const [road, setRoad] = useState<{ key: string; paths: MapProps['paths']; legs?: (RoadLeg | null)[] }>()
  useEffect(() => {
    const groups: ReturnType<typeof roadGroups> = JSON.parse(pathKey)
    if (!groups.length) return
    let live = true
    continuousRoads(groups, roadPaths).then((r) => { if (live) setRoad({ key: pathKey, ...r }) }, () => {})
    return () => { live = false }
  }, [pathKey])
  // 목록도 지도와 같은 구간에만 이동 시간을 표시한다.
  const legs = new Map<string, RoadLeg>()
  if (road?.key === pathKey) {
    road.legs?.forEach((leg, i) => {
      const a = knownPins[i], b = knownPins[i + 1]
      if (!leg || !a || !b || b.n !== a.n + 1) return
      const from = itemOf(a.key), to = itemOf(b.key)
      if (!from || !to || from.type === 'flight' || to.type === 'flight' || (from.type === 'hotel' && !a.key.endsWith(OUT))) return
      if (ride?.meeting_ids.includes(a.key) || ride?.meeting_ids.includes(b.key)) return
      legs.set(a.key, leg)
    })
  }
  const shownDay = day && { ...day, rows: day.rows.map((row, k) => {
    const leg = row.key.endsWith(OUT) && legs.get(row.key)
    if (leg) {
      const at = new Date(Date.parse(day.rows[k + 1].at) - leg.minutes * 60_000).toISOString()
      return { ...row, at, time: hhmm(at, tz) }
    }
    const place = lookup.picked[row.key]?.label ?? lookup.results[row.key]?.maps_query
    if (place) return row.detail === NO_PLACE ? { ...row, detail: place === row.title ? undefined : place } : row
    const lost = missing.find((i) => i.id === row.key && i.type === 'appointment')
    if (!canDelete || !lost || (lookup.busy && !lookup.results[row.key])) return row
    return { ...row, detail: <>{row.detail}
      <button type="button" className="mt-1 flex min-h-11 items-center gap-1 font-semibold text-link" onClick={() => { setAsking(null); setPlacing({ id: row.key }) }}>
        <MapPin size={16} aria-hidden />{lost.place_id ? '장소 다시 정하기' : '장소 정하기'}</button></> }
  }) }
  const plan = status === 'approved' ? '바꾼 이동 계획' : status === 'pending_approval' ? '이동 방법을 아직 정하지 않았어요' : ''
  const route = day && !grid ? groundRoute({ ...v, items: mapItems }, day, trip) : undefined
  const showMap = !grid && (pins.length > 0 || !!(route?.origin.point || route?.pickup?.point || route?.destination.point))
  const map = {
    pins, title: `${dayNumber}일차 일정 지도`, still: dragging, height: 260 - lift,
    onPin: (p: Pin) => { if (lift < 0) setLift(0); goRow(p.key, lift < 0 ? 340 : 0) },
    focus, onClearFocus: () => setFocus(null), paths: road?.key === pathKey ? road.paths : undefined,
  }
  // 좌표가 없는 번호를 별도로 알려 준다.
  const unplaced = (day?.rows ?? []).flatMap((x, k) => x.muted || x.key === 'move' || pins.some((p) => p.key === x.key) ? [] : [k + 1])

  return (
    <>
      <div className="fade-in max-[370px]:-mx-3.5 max-[370px]:overflow-x-clip max-[370px]:px-3.5">
        <div className="flex items-start justify-between gap-3">
          <h1>{tripTitle(r.personalTrip?.scenario_id === 'custom' ? r.personalTrip.label : null, v.flight?.flight, airport(v.flight?.location))}</h1>
          {canDelete && onAdd && <button type="button" onClick={onAdd} className="btn mt-0.5 min-h-11 shrink-0 px-3.5 text-sm"><Plus size={17} aria-hidden />일정 추가</button>}
        </div>
        <p className="sub">{rows.length ? tripDates(rows[0].at, rows.at(-1)!.at, tz) : ''}{plan && ` · ${plan}`}</p>
        {!days.length && <div className="flex min-h-[45dvh] flex-col items-center justify-center text-center">
          <CalendarPlus size={34} strokeWidth={1.6} className="text-icon" aria-hidden />
          <b className="mt-3 text-[17px]">아직 일정이 없어요</b>
          <p className="sub">예약을 불러오거나, 루티에게<br />“내일 오후 3시 카페 약속 추가해 줘”라고 말해 보세요.</p>
          <div className="mt-5 flex gap-2">
            <button type="button" className="btn-main" onClick={() => go('bookings')}>예약 불러오기</button>
            <button type="button" className="btn" onClick={() => go('chat')}>루티에게 말하기</button>
          </div>
        </div>}

        {(offer || ride) && hotel && (!route || route.approved) && (
          <div className="box">
            <small className="text-[13px] text-sub">{c?.kind === 'flight' ? '대체 항공편' : `${airport(v.flight?.location)}공항　→　${hotel.name}`}</small>
            {c ? (
              <>
                <h2 className="mt-1.5 mb-1.5">{altName(trip, c)} · {altCost(c)}</h2>
                <p className="sub">{appliedFlight ? (v.flight?.vendor_status === 'confirmed' ? '항공사가 변경을 확인했어요.' : '내 일정에만 반영했어요. 항공권은 항공사에서 직접 바꿔 주세요.')
                  : status === 'approved' ? '내 일정에 반영했어요.'
                  : status === 'rejected' ? `이 방법을 더 좋아한다고 기억할게요. ${rejectionSummary(v)}`
                    : c.kind === 'flight' ? '아직 반영 전이에요. 비용은 항공편 변경만 더한 금액이에요.'
                    : `아직 반영 전이에요. 정해 둔 ${won(v.budget ?? 0)} 안에서 갈 수 있어요.`}</p>
                {ride && applied && !appliedFlight && (
                  <div className="mt-3 space-y-1.5 border-t border-line pt-3 text-sm">
                    <div className="flex justify-between"><span>숙소 도착 예상</span><b>{hhmm(ride.arrive, tz)}</b></div>
                    {meetings.map(i => <div key={i.id} className="flex justify-between gap-2">
                      <span>{i.name}</span><b>{hhmm(i.at!, tz)}</b>
                    </div>)}
                    {v.items.filter(i => i.type === 'rental' && i.status !== 'cancelled' && i.vendor_status && i.vendor_status !== 'not_requested')
                      .map(i => <div key={i.id} className="flex justify-between gap-2"><span>렌터카 인수</span>
                        <b>{VENDOR[i.vendor_status!].text}</b></div>)}
                  </div>
                )}
              </>
            ) : (
              <>
                <h2 className="mt-1.5 mb-1.5">{status === 'rejected' ? '제안을 거절했어요' : '조건에 맞는 이동 방법이 없어요'}</h2>
                <p className="sub">{status === 'rejected' ? rejectionSummary(v) :
                  missedCheckin ? '숙소에 늦은 체크인을 문의해 주세요.' : '왜 어려운지 이동 방법 비교에서 볼 수 있어요.'}</p>
              </>
            )}
            {c?.kind === 'flight' && !!c.unconfirmed?.length && (
              <p className="sub">확인 필요 · {c.unconfirmed.map((id) => v.items.find((i) => i.id === id)?.name ?? id).join(', ')}</p>
            )}
            {offer && <button type="button" className="link" onClick={() => go('alternatives')}>
              {status === 'pending_approval' ? '이동 방법 고르기' : '이동 방법 비교 보기'} →
            </button>}
          </div>
        )}

        {appliedFlight && c.booking_card && v.flight?.vendor_status === 'waiting' && (
          <FlightBooking card={c.booking_card} tz={tz} />
        )}

        <div id="day-map" className="scroll-mt-20">
          {route ? <RouteMap {...map} route={route} onOptions={() => go('alternatives')}
            key={JSON.stringify([trip.trip_id, r.personalTrip?.trip_id, r.personalTrip?.instance_id, r.run?.entry.id, day?.key, route])} />
            : showMap && <DayMap {...map} key={day?.key} />}
        </div>
        <div ref={sheet} className={`relative -mx-[21px] rounded-t-3xl bg-white px-[21px] pb-2 ${dragging ? 'select-none' : ''}`}>
          {showMap && <button type="button" aria-label={dir > 0 ? '목록 올리기' : '지도 펼치기'} aria-expanded={lift <= 0}
            onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}
            onClick={(e) => { if (e.detail === 0) step(lift, measure()) }}
            className="-mx-[21px] flex h-7 w-[calc(100%+42px)] cursor-grab touch-none items-end justify-center active:cursor-grabbing">
            <span className="block h-1 w-10 rounded-full bg-field" aria-hidden />
          </button>}
          {!grid && day && !route && !locating && (!pins.length || unplaced.length > 0) && <p className="pt-2 text-[13px] text-sub">{!pins.length ? '장소 위치를 찾지 못해 목록만 보여 드려요.'
            : `${unplaced.join(', ')}번은 위치를 찾지 못해 지도에 없어요.`}</p>}
          {locating && <MapLocations items={missing} lookup={lookup} />}
          {day && <div className={`mb-5 flex items-center gap-2 ${route && !showMap ? '' : 'mt-3'}`}>
            <div role="group" aria-label="날짜 고르기" className="-ml-[21px] flex min-w-0 flex-1 gap-2 overflow-x-auto py-1 pl-[21px] [scrollbar-width:none]">
              {grid ? <b className="flex min-h-11 items-center text-[17px]">전체 시간표</b> : days.map((d) => (
                <button key={d.key} type="button" aria-pressed={d.key === day.key} onClick={() => { setSelectedKey(d.key); setFocus(null) }}
                  className="min-h-11 flex-none rounded-full bg-chip px-4 text-sm font-semibold text-sub aria-pressed:bg-ink aria-pressed:text-white">
                  {dayNo(days, d)}일차 <span className="font-normal">{d.date}{d.label && ` ${d.label}`}</span>
                </button>
              ))}
            </div>
            <button type="button" className="min-h-11 shrink-0 text-sm font-medium text-sub" onClick={() => setGrid(!grid)}>{grid ? '하루씩 보기' : '전체 시간표'}</button>
          </div>}
        {grid ? <TimeGrid days={days} tz={tz} open={openRow} /> : shownDay && <Timeline single now={now} nextKey={nextKey} legs={legs} days={[shownDay]} renderRow={(row) => asking === row.key ? (
          <div role="group" aria-label="일정 지우기" className="relative mb-6 rounded-2xl bg-surface p-4">
            <b className="block">‘{row.title}’ 일정을 지울까요?</b>
            <div className="mt-3 flex gap-2">
            <button type="button" disabled={saving} onClick={() => setAsking(null)} className="btn flex-1">취소</button>
            <WaitButton busy={saving} onClick={() => change(() => deleteItem(row.key), '지우지 못했어요.')} className="btn-main flex-1 bg-warn">{saving ? '지우고 있어요' : '지우기'}</WaitButton>
            </div>
          </div>
        ) : placing?.id === row.key ? (
          <div role="group" aria-label="장소 정하기" className="relative mb-6 rounded-2xl bg-surface p-4">
            <b className="mb-3 block">‘{row.title}’ 장소 정하기</b>
            <PlaceSearch label="어디로 가나요?" start={placeWords(itemOf(row.key))} picked={placing.spot} onPick={(spot) => setPlacing({ id: row.key, spot })} />
            <div className="mt-3 flex gap-2">
              <button type="button" disabled={saving} onClick={() => setPlacing(null)} className="btn flex-1">취소</button>
              <WaitButton busy={saving} disabled={!placing.spot} onClick={() => change(() => setItemPlace(row.key, placing.spot!), '장소를 정하지 못했어요.')}
                className="btn-main flex-1">{saving ? '정하고 있어요' : '이 장소로 정하기'}</WaitButton>
            </div>
          </div>
        ) : undefined} onNumber={(row) => showMap && pins.some((p) => p.key === row.key) ? () => toMap(row.key) : undefined} />}
        </div>
        {!!days.length && <p className="sub mt-2 border-t border-line pt-4">여기서 일정을 바꿔도 실제 예약은 바뀌지 않아요. 예약 변경과 취소는 예약한 곳에서 해 주세요.</p>}
      </div>
      <BottomBar page="itinerary" go={go} cta={offer?.drafts.length ? (
        <button type="button" className="primary" onClick={() => go('messages')}>보낼 문구 확인하기</button>
      ) : undefined} />
    </>
  )
}
