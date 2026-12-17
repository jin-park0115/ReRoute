import { CloudRain } from 'lucide-react'
import { dayLabel, hhmm } from '../../services/tripView'
import type { WeatherAdvice } from '../../types/records'

/** 계산과 후보 선택은 서버가 한다. 기록에 있는 실제 비교 결과만 보여 준다. */
export function WeatherNotice({ advice: w, tz }: { advice: WeatherAdvice; tz: string }) {
  const live = w.source_record_id.startsWith('OPEN-METEO-')
  return (
    <section className="box" aria-label="야외 일정 비 예보">
      <div className="flex items-center gap-2 text-sm font-semibold text-primary">
        <CloudRain size={18} aria-hidden />{w.area} · {dayLabel(w.start, tz)}
      </div>
      <h2 className="mt-3">{w.name}</h2>
      <p>{hhmm(w.start, tz)}~{hhmm(w.end, tz)} 강수 확률은 최대 <b>{w.peak_pct}%</b>예요.</p>
      {w.suggested_start && w.suggested_pct !== null ? (
        <div className="my-3 rounded-xl bg-sky-50 p-3">
          <b>{hhmm(w.suggested_start, tz)}에 시작해 보는 건 어때요?</b>
          <p className="mt-1 text-sm">강수 확률이 최대 {w.suggested_pct}%로 낮아지고 다른 일정과 겹치지 않아요.</p>
        </div>
      ) : <p className="my-3">조건에 맞는 다른 시간을 찾지 못했어요.</p>}
      <p className="sub">기존 일정은 그대로예요. 이동 시간은 따로 확인해 주세요.</p>
      {live && <p className="sub mt-2">
        <a className="underline" href="https://open-meteo.com/" target="_blank" rel="noreferrer">Open-Meteo</a>
        {' · '}<a className="underline" href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>
        {' · 시간대별 강수 확률 최댓값'}
      </p>}
      <details className="mt-3 border-t border-field pt-3 text-sm">
        <summary className="cursor-pointer font-semibold">예보와 시간대별 비교</summary>
        <p className="sub">{dayLabel(w.issued_at, tz)} {hhmm(w.issued_at, tz)} {live ? '조회 · Open-Meteo' : '기준 · 예제 예보'}</p>
        <ul className="mt-2 space-y-1">
          {w.comparisons.map((line) => <li key={line}>{line}</li>)}
        </ul>
      </details>
    </section>
  )
}
