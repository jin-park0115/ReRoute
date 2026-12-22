// 내 일정: 여행 전체 시간표. 날짜마다 번호 점·시각을 왼쪽 세로줄에, 일정 카드를 오른쪽에, 일정 사이에 걸리는 시간을 둔다
import { Car } from 'lucide-react'
import type { RoadLeg } from '../../services/api'
import type { ReactNode } from 'react'
import { duration, minutesBetween } from '../../services/tripView'
import type { LineProps } from '../common/ui'
import { TINT } from '../common/labels'
import { Badge } from '../common/ui'

export type TimelineRow = LineProps & { at: string; key: string; category: string; delayed?: boolean }
export interface TimelineDay { key: string; label: string; date: string; rows: TimelineRow[] }

/** 며칠째인지. 일정이 없는 날이 끼어도 날짜대로 센다 */
export function dayNo(days: TimelineDay[], day: TimelineDay) {
  const first = Math.min(...days.map(d => Date.parse(d.key)))
  const n = Math.round((Date.parse(day.key) - first) / 86_400_000) + 1
  return Number.isFinite(n) ? n : days.indexOf(day) + 1
}

// 일정 종류 표시 색. 먹고 마시는 곳은 한눈에 구분되게 따뜻한 색
function Gap({ leg, from, to }: { leg?: RoadLeg; from: TimelineRow; to: TimelineRow }) {
  if (!leg) return <div className="h-5" />
  const short = leg.minutes - minutesBetween(from.at, to.at)
  const distance = leg.meters && (leg.meters < 1000 ? leg.meters + 'm' : +(leg.meters / 1000).toFixed(1) + 'km')
  return (
    <p className={`ml-[60px] flex min-h-10 items-center gap-1.5 pl-3 text-sm font-medium ${short > 0 ? 'text-warn' : 'text-sub'}`}>
      <Car size={16} className="shrink-0" aria-hidden />
      <span>차로 약 {duration(leg.minutes)}{distance && ` · ${distance}`}{short > 0 && ` · ${duration(short)} 부족해요`}</span>
    </p>
  )
}

function Row({ row, n, past, next, children, onNumber }: {
  row: TimelineRow; n: number; past: boolean; next: boolean; children?: ReactNode; onNumber?: () => void
}) {
  const tone = row.badge?.tone
  const risk = tone === 'warn' || row.delayed
  const dot = `grid size-7 place-items-center rounded-full text-[13px] font-bold ${next ? 'ring-4 ring-[#ebe8ff]' : ''} ${row.muted ? 'bg-field text-white' : risk ? 'bg-[#d02b35] text-white' : 'bg-[#7568c9] text-white'}`
  return (
    <div aria-current={next ? 'step' : undefined} className={`relative flex min-h-[76px] gap-3 ${past && !risk ? 'saturate-50' : ''}`}>
      <div className="z-[1] flex w-12 flex-none flex-col items-center self-start bg-white pt-3 pb-1.5">
        {onNumber
          ? <button type="button" onClick={onNumber} aria-label={`${n}번 지도에서 보기`}
            className={`${dot} relative transition-transform active:scale-90 before:absolute before:-inset-2 before:content-['']`}>{n}</button>
          : <span className={dot}>{n}</span>}
        <small className={`mt-1.5 text-center text-[13px] font-semibold tabular-nums ${risk ? 'text-warn' : 'text-ink'}`}>{row.time}</small>
      </div>
      {/* 카드를 눌러도 지도로(안의 지우기 단추는 제외). 키보드는 번호 단추로 */}
      <div onClick={onNumber && ((e) => { if (!(e.target as Element).closest('button, a')) onNumber() })}
        className={`flex min-w-0 flex-1 items-center gap-2 rounded-2xl bg-white p-4 shadow-[0_2px_10px_rgb(21_44_54/0.07)] ${row.muted ? 'opacity-55' : ''} ${
          onNumber ? 'cursor-pointer transition-transform active:scale-[0.99]' : ''}`}>
        <div className="min-w-0 flex-1">
          <b className="block text-[16px] leading-snug">{row.title}</b>
          <small className={`mt-1 inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[12px] font-semibold ${TINT[row.category] ?? 'bg-chip text-sub'}`}>
            <row.icon size={13} strokeWidth={2.2} aria-hidden />{row.category}
          </small>
          {row.detail && <p className="mt-1 text-sm leading-snug">{row.detail}</p>}
        </div>
        {row.badge && <Badge tone={row.badge.tone}>{row.badge.text}</Badge>}
        {children}
      </div>
    </div>
  )
}

/** 날짜 칩을 누르면 그 날로 내려간다 */
export function Timeline({ days, renderRow, single, onNumber, now, nextKey, legs }: {
  days: TimelineDay[]
  now?: number
  nextKey?: string
  legs?: Map<string, RoadLeg>
  single?: boolean // 하루만 보일 때: 날짜 칩·머리 없이
  renderRow?: (row: TimelineRow) => ReactNode | undefined // 지우기 확인처럼 줄을 바꿔 그릴 때
  onNumber?: (row: TimelineRow) => (() => void) | undefined // 지도에 핀이 있는 일정이면 번호를 눌러 지도로
}) {
  const jump = (key: string) => document.getElementById(`day-${key}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  return (
    <>
      {!single && days.length > 1 && (
        <nav className="-mx-[21px] mt-4 flex gap-2 overflow-x-auto px-[21px] [scrollbar-width:none]" aria-label="날짜">
          {days.map((d) => (
            <button key={d.key} type="button" onClick={() => jump(d.key)}
              className="min-h-11 flex-none rounded-full bg-chip px-4 text-sm font-semibold">
              {dayNo(days, d)}일차 <span className="font-normal text-sub">{d.date}</span>
            </button>
          ))}
        </nav>
      )}
      {days.map((d) => (
        <section key={d.key} id={`day-${d.key}`} className="scroll-mt-4">
          {!single && <h2 className="flex items-baseline gap-1.5">{dayNo(days, d)}일차 <span className="text-[15px] font-normal text-sub">{d.date}{d.label && ` · ${d.label}`}</span></h2>}
          <div className="relative">
            {d.rows.map((row, n) => {
              const following = d.rows[n + 1]
              return (
                <div key={row.key} id={`row-${row.key}`} className="relative scroll-mt-24 rounded-2xl">
                  {following && <span aria-hidden className="absolute top-[26px] -bottom-[26px] left-[23px] border-l-2 border-dashed border-[#d6d1f2]" />}
                  {renderRow?.(row) ?? <Row row={row} n={n + 1} past={now != null && Date.parse(row.at) < now}
                    next={row.key === nextKey} onNumber={onNumber?.(row)}>{row.action}</Row>}
                  {following && <Gap leg={legs?.get(row.key)} from={row} to={following} />}
                </div>
              )
            })}
          </div>
        </section>
      ))}
    </>
  )
}
