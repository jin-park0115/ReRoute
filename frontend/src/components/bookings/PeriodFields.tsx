import { periodError, type TripPeriod } from '../../services/tripPeriod'

const field = 'mt-1 block min-h-11 w-full rounded-xl border border-field bg-white px-3 text-base'

/** 여행 시작일·종료일. 온보딩 끝과 메일 연결 화면이 같이 쓴다 */
export function PeriodFields({ value, onChange }: { value: TripPeriod; onChange: (p: TripPeriod) => void }) {
  const error = value.start && value.end ? periodError(value) : null
  return (
    <div>
      <div className="grid grid-cols-2 gap-3">
        <label className="text-sm font-semibold">
          가는 날
          <input type="date" className={field} value={value.start} max={value.end || undefined}
            onChange={(e) => onChange({ ...value, start: e.target.value })} />
        </label>
        <label className="text-sm font-semibold">
          오는 날
          <input type="date" className={field} value={value.end} min={value.start || undefined}
            onChange={(e) => onChange({ ...value, end: e.target.value })} />
        </label>
      </div>
      {error && <p role="alert" className="sub mt-2 text-warn">{error}</p>}
    </div>
  )
}
