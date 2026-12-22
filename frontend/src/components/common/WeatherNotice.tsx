import { CloudRain, Wind, TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'
import { dayLabel, hhmm } from '../../services/tripView'
import type { WeatherAdvice, WeatherPick } from '../../types/records'

/** 핵심(언제·무슨 예보·추천 하나)만 펼치고 근거는 '자세히'로 접는다. 계산과 후보 선택은 서버가 한다.
 *  children: 루티의 추천. 없으면 기록의 시간 제안. pick: 추천 카드가 있으면 제목이 일정 이름을 대신한다 */
export function WeatherNotice({ advice: w, tz, pick, children, action }: {
  advice: WeatherAdvice; tz: string; pick?: WeatherPick | null; children?: ReactNode; action?: ReactNode
}) {
  const live = w.source_record_id.startsWith('OPEN-METEO-')
  const hazards = w.hazards?.length ? w.hazards : ['비']
  const rain = hazards.some(h => h === '비' || h === '폭우')
  const Icon = w.restrict_travel ? TriangleAlert : hazards.some(h => h === '강풍' || h === '돌풍') ? Wind : CloudRain
  return (
    <section className="box" aria-label="야외 일정 기상 예보">
      <p className="flex items-center gap-2 text-sm font-semibold text-primary">
        <Icon size={18} className="shrink-0" aria-hidden />
        <span className="min-w-0 flex-1">{dayLabel(w.start, tz).split(' · ')[0]} {hhmm(w.start, tz)} · {hazards.join('·')} 예보{rain && ` ${w.peak_pct}%`}</span>
        {live && <a className="text-xs font-normal text-sub underline" href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>}
      </p>
      {!pick && <h2 className="mt-2">{w.name}</h2>}
      {w.restrict_travel && <p className="mt-2 text-sm text-warn">외부 이동 추천 보류 · 공식 기상 특보를 확인해 주세요.</p>}
      {children ?? (!w.restrict_travel && <p className="mt-1">{w.suggested_start && w.suggested_pct !== null
        ? <><b>{hhmm(w.suggested_start, tz)}에 시작해 보는 건 어때요?</b> 강수 확률 최대 {w.suggested_pct}%</>
        : '조건에 맞는 다른 시간을 찾지 못했어요.'}</p>)}
      <details className="mt-3 text-sm">
        <summary className="cursor-pointer text-sub">자세히</summary>
        <ul className="mt-2 list-disc space-y-1 pl-5">
          {pick?.selection === 'rule' && <li>AI 없이 기본 규칙으로 골랐어요.</li>}
          {[...(pick?.reasons.slice(1) ?? []), ...(pick?.warnings.slice(1) ?? []), ...(w.evidence ?? [])].map(t => <li key={t}>{t}</li>)}
          {!children && w.suggested_start && w.suggested_wind_ms != null && w.suggested_gust_ms != null &&
            <li>{hhmm(w.suggested_start, tz)} 시작 · 풍속 최대 {w.suggested_wind_ms}m/s · 돌풍 최대 {w.suggested_gust_ms}m/s</li>}
          {w.comparisons.map(t => <li key={t}>{t}</li>)}
        </ul>
        <p className="sub">{w.area} 예보 · {dayLabel(w.issued_at, tz)} {hhmm(w.issued_at, tz)} {live
          ? <>조회 · <a className="underline" href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a> · 시간대별 최댓값</>
          : '기준 · 예제 예보'}</p>
        <p className="sub">{!children && '기존 일정은 그대로예요. '}ReRoute의 내부 판단이에요. 공식 기상 특보는 기상 당국에서 확인해 주세요.</p>
        {action}
      </details>
    </section>
  )
}
