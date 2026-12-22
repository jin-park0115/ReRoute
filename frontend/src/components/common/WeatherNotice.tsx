import { CloudRain, Wind, TriangleAlert } from 'lucide-react'
import { dayLabel, hhmm } from '../../services/tripView'
import type { WeatherAdvice } from '../../types/records'

/** 계산과 후보 선택은 서버가 한다. 기록에 있는 실제 비교 결과만 보여 준다. recommended: 루티 추천 카드가 있어 시간 제안은 겹친다 */
export function WeatherNotice({ advice: w, tz, recommended }: { advice: WeatherAdvice; tz: string; recommended?: boolean }) {
  const live = w.source_record_id.startsWith('OPEN-METEO-')
  const blocked = w.restrict_travel
  const Icon = blocked ? TriangleAlert : w.hazards?.some(h => h === '강풍' || h === '돌풍') ? Wind : CloudRain
  return (
    <section className="box" aria-label="야외 일정 기상 예보">
      <div className="flex items-center gap-2 text-sm font-semibold text-primary">
        <Icon size={18} aria-hidden />{w.area} · {dayLabel(w.start, tz)}
      </div>
      <h2 className="mt-3">{w.name}</h2>
      <p>{hhmm(w.start, tz)}~{hhmm(w.end, tz)} 강수 확률은 최대 <b>{w.peak_pct}%</b>예요.</p>
      {w.evidence?.length ? <div className="my-3 rounded-xl bg-amber-50 p-3 text-sm text-amber-950">
        <b>{blocked ? '외부 이동 추천 보류' : '야외 일정 주의'} · {w.hazards?.join(' · ')}</b>
        {w.evidence.map(line => <p key={line} className="mt-1">{line}</p>)}
        <p className="mt-2">ReRoute의 내부 판단이에요. 공식 기상 특보는 기상 당국에서 확인해 주세요.</p>
      </div> : null}
      {blocked ? <p className="my-3 font-semibold">지금은 다른 시간이나 장소로 이동하는 제안을 보류할게요.</p>
        : recommended ? null : w.suggested_start && w.suggested_pct !== null ? (
        <div className="my-3 rounded-xl bg-sky-50 p-3">
          <b>{hhmm(w.suggested_start, tz)}에 시작해 보는 건 어때요?</b>
          <p className="mt-1 text-sm">강수 확률 최대 {w.suggested_pct}%
            {w.suggested_wind_ms != null && w.suggested_gust_ms != null &&
              <> · 풍속 최대 {w.suggested_wind_ms}m/s · 돌풍 최대 {w.suggested_gust_ms}m/s</>}
          </p>
          <p className="mt-1 text-sm">기상 지표가 감지 기준 미만이고 다른 일정과 겹치지 않아요.</p>
        </div>
      ) : <p className="my-3">조건에 맞는 다른 시간을 찾지 못했어요.</p>}
      <p className="sub">기존 일정은 그대로예요. 이동 시간은 따로 확인해 주세요.</p>
      {live && <p className="sub mt-2">
        <a className="underline" href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>
        {' · '}<a className="underline" href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>
        {' · 시간대별 강수 확률 최댓값'}
      </p>}
      {w.comparisons.length > 0 && <details className="mt-3 border-t border-field pt-3 text-sm">
        <summary className="cursor-pointer font-semibold">예보와 시간대별 비교</summary>
        <p className="sub">{dayLabel(w.issued_at, tz)} {hhmm(w.issued_at, tz)} {live ? '조회 · Open-Meteo' : '기준 · 예제 예보'}</p>
        <ul className="mt-2 space-y-1">
          {w.comparisons.map((line) => <li key={line}>{line}</li>)}
        </ul>
      </details>}
      {!w.comparisons.length && <p className="sub">{dayLabel(w.issued_at, tz)} {hhmm(w.issued_at, tz)} {live ? '조회 · Open-Meteo' : '기준 · 예제 예보'}</p>}
    </section>
  )
}
