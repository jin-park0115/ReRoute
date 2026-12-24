import type { TripPeriod } from '../../services/tripPeriod'
import { DateField } from '../common/DateField'

/** 여행 시작일·종료일. 새 여행 만들기와 메일 연결 화면이 같이 쓴다 */
export function PeriodFields({ value, onChange }: { value: TripPeriod; onChange: (p: TripPeriod) => void }) {
  return <DateField range label="여행 기간" title="언제 여행하세요?" value={value} onChange={onChange} />
}
