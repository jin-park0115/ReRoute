import { useState } from 'react'
import { airport } from '../common/labels'
import { checkTaxi, type TaxiResult } from '../../services/api'
import { dayKey, dayLabel, hhmm, when, won } from '../../services/tripView'
import type { ServerTrip, TaxiEstimate } from '../../types/records'

export function pointFrom(text: string) {
  const pair = text.trim().split(/\s*,\s*|\s+/)
  if (pair.length !== 2 || !pair.every(v => /^\d+(\.\d+)?$/.test(v))) return
  const [latitude, longitude] = pair.map(Number)
  if (latitude >= 33 && latitude <= 39 && longitude >= 124 && longitude <= 132) return { latitude, longitude }
}

function Estimate({ value: e, trip }: { value: TaxiEstimate; trip: ServerTrip }) {
  const tz = trip.tz
  const target = trip.items.find(i => i.id === e.destination_id && i.status !== 'cancelled'
    && i.revision === e.destination_revision)
  return <>
    <p className="mt-2">{airport(e.airport)}공항 → {target?.name ?? '목적지 재확인 필요'}</p>
    <h3 className="mt-1 text-lg font-bold tabular-nums">약 {e.minutes}분 · {won(e.cost)}</h3>
    <p className="sub">{dayLabel(e.depart, tz)} {hhmm(e.depart, tz)} 출발 → {when(e.arrive, tz, e.depart)} 도착 예상</p>
    <p className="sub">택시비 {won(e.taxi)} + 통행료 {won(e.toll)} · 환승 0회</p>
    <small className="block text-sub">카카오모빌리티 · {dayLabel(e.checked_at, tz)} {hhmm(e.checked_at, tz)} 조회
      <span className="block">{e.traffic_basis === 'forecast' ? '공항 출발 예정 시각의 교통 예측' : '조회 당시 교통 기준'}</span>
    </small>
  </>
}

export function AirportTaxi({ trip, sync }: { trip: ServerTrip; sync: (trip: ServerTrip) => boolean }) {
  const airports = trip.taxi_airports ?? {}
  const flights = trip.items.filter(i => Object.hasOwn(airports, i.id) && i.type === 'flight' && i.status !== 'cancelled')
  const targets = trip.items.filter(i => ['hotel', 'appointment'].includes(i.type) && i.status !== 'cancelled')
  const [flightId, setFlight] = useState(flights.length === 1 ? flights[0].id : '')
  const [targetId, setTarget] = useState('')
  const [coords, setCoords] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<TaxiResult>()
  const [error, setError] = useState('')
  const target = targets.find(i => i.id === targetId)
  const deadline = target?.type === 'hotel' ? target.checkin_until : target?.at
  const stored = target?.place_coords
  const point = stored ? pointFrom([stored.latitude, stored.longitude].join(',')) : pointFrom(coords)
  const notice = trip.airport_taxi_notice
  const saved = notice ? undefined : trip.airport_taxi
  if ((!trip.taxi_airports && !saved && !notice) || trip.scenario_id !== 'custom') return null

  const clear = () => { setResult(undefined); setError('') }
  const submit = async (quoteId?: string) => {
    if (!trip.trip_id || !airports[flightId] || !target || !point || busy) return
    setBusy(true)
    clear()
    try {
      const reply = await checkTaxi(quoteId ? { quote_id: quoteId } : {
        trip_id: trip.trip_id, flight_id: flightId, destination_id: target.id,
        airport: airports[flightId], destination: point, confirmed: true,
      })
      if (reply.trip.trip_id !== trip.trip_id) throw new Error()
      if (!sync(reply.trip)) throw new Error()
      if (reply.status === 'hold') setCoords('')
      setResult(reply)
    } catch {
      setError('견적을 확인할 수 없어요. 여행을 다시 열고 조회해 주세요.')
    } finally {
      setBusy(false)
    }
  }

  return <section className="box" aria-label="공항 편도 택시">
    <h2 className="mt-0">공항에서 택시로 이동</h2>
    {notice && <p role="status" className="mt-2 font-semibold">{notice}</p>}
    {saved && <div className="my-3 rounded-xl bg-white p-3">
      <b>승인 당시의 편도 예상치</b>
      <Estimate value={saved} trip={trip} />
    </div>}
    {trip.taxi_airports && (!flights.length || !targets.length
      ? !notice && <p className="sub">도착 공항과 숙소 또는 약속 장소를 확인해 주세요.</p>
      : <fieldset disabled={busy} className="mt-3 grid gap-3">
        <label>도착 항공편
          <select className="mt-1 w-full rounded-xl border border-field bg-white p-3" value={flightId}
            onChange={e => { setFlight(e.target.value); clear() }}>
            <option value="">도착 항공편 선택</option>
            {flights.map(f => <option value={f.id} key={f.id}>{f.flight} · {airport(airports[f.id])}공항 {f.arrive && dayLabel(f.arrive, trip.tz)}</option>)}
          </select>
        </label>
        <label>목적지
          <select className="mt-1 w-full rounded-xl border border-field bg-white p-3" value={targetId}
            onChange={e => { setTarget(e.target.value); setCoords(''); clear() }}>
            <option value="">숙소 또는 약속 선택</option>
            {targets.map(t => {
              const at = t.type === 'hotel' ? t.checkin_until : t.at
              const repeated = targets.some(other => other.id !== t.id && other.name === t.name)
              return <option key={t.id} value={t.id}>{t.name} · {t.type === 'hotel' ? '숙소' : '약속'}
                {repeated && at && ` ${dayKey(at, trip.tz).slice(5)} ${hhmm(at, trip.tz)}`}</option>
            })}
          </select>
        </label>
        {deadline && <p className="sub mt-0">{target?.type === 'hotel' ? '체크인 마감' : '약속 시각'} · {dayLabel(deadline, trip.tz)} {hhmm(deadline, trip.tz)}</p>}
        {target?.location && target.location !== target.name && <p className="sub">등록 위치 · {target.location}</p>}
        {target && (stored ? <p className="sub">장소 좌표 · {stored.latitude}, {stored.longitude}</p>
          : <label>지도에서 확인한 목적지 좌표
            <input className="mt-1 w-full rounded-xl border border-field bg-white p-3" value={coords}
              autoComplete="off" placeholder="위도, 경도" onChange={e => { setCoords(e.target.value); clear() }} />
            {!point && <span className="sub"> 정확한 위치를 확인해야 조회할 수 있어요.</span>}
          </label>)}
        <p className="sub">조회와 승인 시 출발·도착 좌표를 카카오모빌리티에 보내요. 출발까지 10분 넘게 남으면 출발 예정 시각도 보내 예측해요. 실제 시간과 요금은 달라질 수 있어요.</p>
        <button type="button" className="link" disabled={!target || !airports[flightId] || !point} onClick={() => submit()}>
          위치 확인 후 편도 예상 요금 조회
        </button>
      </fieldset>)}
    <div aria-live="polite">
      {busy && <p>현재 교통 상황을 확인하고 있어요.</p>}
      {error && <p>{error}</p>}
      {result?.message && <p className="mt-2 font-semibold">{result.message}</p>}
      {result?.status === 'approved' ? saved && <p>앱에 저장했어요. 택시 호출과 결제는 직접 해 주세요.</p>
        : result?.estimate && <>
          <Estimate value={result.estimate} trip={trip} />
          <p className="mt-2">{result.reason}</p>
          {result.note && <p className="sub">{result.note}</p>}
          {result.status === 'pending' && result.quote_id &&
            <button type="button" className="primary mt-3" onClick={() => submit(result.quote_id)}>다시 확인하고 이동 계획 저장</button>}
        </>}
    </div>
  </section>
}
