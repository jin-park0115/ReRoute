import { useState } from 'react'
import { clearChat, finishTrip, followCommon, saveCommon, type OnboardingTrip } from '../../services/api'
import type { Traveler } from '../../services/onboarding'

const fields = [
  ['preferred_transport', '선호 이동 수단', [['any', '상관없음'], ['taxi', '택시'], ['limousine', '리무진'], ['public', '대중교통']]],
  ['decide_style', '추천 방식', [['compare', '직접 비교'], ['pick', '루티 추천']]],
  ['buffer_min', '여유 시간', [[0, '없음'], [15, '15분'], [30, '30분']]],
  ['allow_flight_change', '대체 항공편', [[true, '허용'], [false, '허용 안 함']]],
  ['checked_bag', '위탁 수하물', [[true, '있음'], [false, '없음']]],
  ['heavy_luggage', '무거운 짐', [[true, '있음'], [false, '없음']]],
] as const

export function TravelMemory({ trip, disabled, onSaved }: {
  trip: OnboardingTrip; disabled: boolean; onSaved: (t: OnboardingTrip) => void
}) {
  const [common, setCommon] = useState<Traveler>(trip.shared ?? {})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function run(action: () => Promise<OnboardingTrip>, question?: string) {
    if (busy || (question && !window.confirm(question))) return
    setBusy(true)
    setError('')
    try {
      const result = await action()
      setCommon(result.shared ?? {})
      onSaved(result)
    } catch (e) {
      setError(e instanceof Error ? e.message : '여행을 다시 열어 주세요.')
    } finally { setBusy(false) }
  }
  const changed = common.max_extra_cost !== trip.shared?.max_extra_cost ||
    fields.some(([key]) => common[key] !== trip.shared?.[key])
  const invalid = common.max_extra_cost !== undefined &&
    (!Number.isSafeInteger(common.max_extra_cost) || common.max_extra_cost < 0)
  const release = (key: string, label: string) => trip.overrides?.includes(key) &&
    <button disabled={changed} className="link" onClick={() => run(() => followCommon(key))}>
      이번 여행의 {label} 지정 해제
    </button>
  return <fieldset className="box min-w-0" disabled={busy || disabled}>
    <h2>{trip.label} · {trip.instance_id?.slice(0, 6)}</h2>
    {trip.expires_at ? <p className="sub">종료된 여행이에요. {new Date(trip.expires_at).toLocaleString('ko-KR')}에 삭제돼요.</p> :
      <>
        <h3 className="mt-4 font-bold">모든 여행에 쓸 공통 취향</h3>
        <p className="sub">이번 여행에 따로 지정한 값은 그대로 유지해요. 지정을 해제하면 공통 취향을 따라요.</p>
        <label className="mt-3 flex items-center justify-between gap-2 text-sm">
          추가 비용 상한(원)
          <input type="number" inputMode="numeric" min={0} step={1} placeholder="서비스 기본값"
            className="min-h-10 w-36 rounded-xl border border-field bg-white px-3 text-right"
            value={common.max_extra_cost ?? ''} onChange={e => {
              const next = { ...common }
              if (e.target.value === '') delete next.max_extra_cost
              else next.max_extra_cost = e.target.valueAsNumber
              setCommon(next)
            }} />
        </label>
        {invalid && <p className="sub text-warn" role="alert">0원 이상의 정수를 입력해 주세요.</p>}
        {release('max_extra_cost', '추가 비용 상한')}
        {fields.map(([key, label, values]) =>
          <div key={key} className="mt-3">
            <label className="flex items-center justify-between gap-2 text-sm">
              {label}
              <select className="min-h-10 rounded-xl border border-field bg-white px-3" value={String(common[key] ?? '')}
                onChange={e => {
                  const item = values.find(([value]) => String(value) === e.target.value)
                  const next = { ...common }
                  if (item) Object.assign(next, { [key]: item[0] })
                  else delete next[key]
                  setCommon(next)
                }}>
                <option value="">서비스 기본값</option>
                {values.map(([value, name]) => <option key={String(value)} value={String(value)}>{name}</option>)}
              </select>
            </label>
            {release(key, label)}
          </div>)}
        <div className="mt-4 flex items-center justify-between gap-2">
          <button className="rounded-xl bg-primary p-3 text-sm text-white disabled:opacity-50" disabled={!changed || invalid}
            onClick={() => run(() => saveCommon(common, trip.shared_revision ?? -1))}>공통 취향 저장</button>
          <button className="link" onClick={() => run(() => saveCommon({}, trip.shared_revision ?? -1),
            '공통 취향만 초기화할까요? 여행별 지정값과 대화는 남아요.')}>공통값 초기화</button>
        </div>
      </>}
    <div className="mt-4 flex justify-between border-t border-field pt-3">
      <button className="link" disabled={changed || !trip.chat.length} onClick={() => run(clearChat,
        '이 여행에서 루티와 나눈 대화와 확인 카드를 모두 지울까요? 일정과 취향은 남아요.')}>이 여행 대화 삭제</button>
      {!trip.expires_at && <button className="link text-warn" disabled={changed} onClick={() => run(finishTrip,
        '이 여행을 종료할까요? 종료 후 수정할 수 없고, 30일 뒤 일정·대화·예약 선택·여행별 기억이 자동 삭제돼요. 공통 취향은 남아요.')}>여행 종료</button>}
    </div>
    {error && <p className="sub text-warn" role="alert">{error}</p>}
  </fieldset>
}
