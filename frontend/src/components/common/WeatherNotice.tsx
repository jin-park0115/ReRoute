import { CloudRain, Wind, TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'
import { plainEvidence } from '../../services/plainText'
import { dayLabel, hhmm } from '../../services/tripView'
import type { WeatherAdvice, WeatherPick } from '../../types/records'

/** 핵심(언제·무슨 예보·추천 하나)만 펼치고 근거는 '자세히'로 접는다. 계산과 후보 선택은 서버가 한다.
 *  children: 루티의 추천. 없으면 기록의 시간 제안. pick: 추천 카드가 있으면 제목이 일정 이름을 대신한다 */
export function WeatherNotice({ advice: w, tz, pick, children }: {
  advice: WeatherAdvice; tz: string; pick?: WeatherPick | null; children?: ReactNode
}) {
  const live = w.source_record_id.startsWith('OPEN-METEO-')
  const hazards = w.hazards?.length ? w.hazards : ['비']
  const rain = hazards.some(h => h === '비' || h === '폭우')
  const Icon = w.restrict_travel ? TriangleAlert : hazards.some(h => h === '강풍' || h === '돌풍') ? Wind : CloudRain
  return (
    <section className="box" aria-label="일정 기상 예보">
      <p className={`flex items-center gap-1.5 text-sm font-semibold ${w.restrict_travel ? 'text-warn' : 'text-sub'}`}>
        <Icon size={18} className="shrink-0" aria-hidden />
        <span className="min-w-0 flex-1">{dayLabel(w.start, tz).split(' · ')[0]} {hhmm(w.start, tz)} · {hazards.join('·')} 예보{rain && ` ${w.peak_pct}%`}</span>
      </p>
      {!pick && <h3 className="mt-2 text-base font-bold">{w.name}</h3>}
      {w.restrict_travel && <p className="mt-2 text-sm text-warn">지금은 이동을 추천하지 않아요. 기상청 특보를 먼저 확인해 주세요.</p>}
      {children ?? (!w.restrict_travel && <p className="mt-1">{w.suggested_start && w.suggested_pct !== null
        ? <><b>{hhmm(w.suggested_start, tz)}에 시작해 보는 건 어때요?</b> 비 올 확률이 {rain && w.suggested_pct < w.peak_pct ? `${w.suggested_pct}%로 낮아져요.` : `최대 ${w.suggested_pct}%예요.`}</>
        : '조건에 맞는 다른 시간을 찾지 못했어요.'}</p>)}
      <details className="fold mt-1 text-sm">
        <summary>자세히</summary>
        <ul className="list-disc space-y-1 pl-5 text-sub">
          {[...(pick?.reasons.slice(1) ?? []), ...(pick?.warnings.slice(1) ?? []), ...(w.evidence ?? [])].map(t => <li key={t}>{plainEvidence(t)}</li>)}
          {!children && w.suggested_start && w.suggested_wind_ms != null && w.suggested_gust_ms != null &&
            <li>{hhmm(w.suggested_start, tz)}에 시작하면 바람 최대 {w.suggested_wind_ms}m/s · 순간 최대 {w.suggested_gust_ms}m/s</li>}
          {!children && <li>기존 일정은 그대로예요.</li>}
          {w.comparisons.map(t => <li key={t}>{plainEvidence(t)}</li>)}
        </ul>
        <p className="mt-2 text-[13px] text-sub">{w.area} · {dayLabel(w.issued_at, tz).split(' · ')[0]} {hhmm(w.issued_at, tz)} {!live && '체험용 '}예보. 실제 날씨와 다를 수 있으니 특보는 기상청에서 확인해 주세요.</p>
        {live && <p className="text-[13px] text-sub">날씨 자료 <a className="underline" href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>
          {' '}(<a className="underline" href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>, 시간대별 최댓값)</p>}
      </details>
    </section>
  )
}
