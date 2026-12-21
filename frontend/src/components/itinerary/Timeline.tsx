// 내 일정: 여행 전체 시간표. 날짜마다 번호 점·시각을 왼쪽 세로줄에, 일정 카드를 오른쪽에, 일정 사이에 걸리는 시간을 둔다
import type { ReactNode } from 'react'
import { duration, minutesBetween } from '../../services/tripView'
import type { LineProps, Tone } from '../common/ui'
import { Badge } from '../common/ui'

export type TimelineRow = LineProps & { at: string; key: string; category: string; delayed?: boolean }
export interface TimelineDay { key: string; label: string; date: string; rows: TimelineRow[] }

// 지도 핀과 같은 색
const DOT: Record<Tone | 'none', string> = {
  warn: 'bg-[#ef7b6b] text-white', ok: 'bg-[#8b7fd6] text-white', neutral: 'bg-[#8b7fd6] text-white', none: 'bg-[#8b7fd6] text-white',
}

function Gap({ from, to }: { from: string; to: string }) {
  const min = minutesBetween(from, to)
  if (min <= 0) return <div className="h-3" aria-hidden />
  return (
    <div className="relative flex h-9 items-center">
      <span className="z-[1] ml-1 rounded-lg border border-line bg-white px-1.5 py-0.5 text-[11px] font-semibold text-sub tabular-nums">
        {duration(min)}
      </span>
    </div>
  )
}

function Row({ row, n, time, children, onNumber }: { row: TimelineRow; n: number; time: ReactNode; children?: ReactNode; onNumber?: () => void }) {
  const tone = row.badge?.tone
  const risk = tone === 'warn'
  const dot = `grid size-6 place-items-center rounded-full text-xs font-bold ${row.muted ? 'bg-field text-white' : DOT[tone ?? 'none']}`
  return (
    <div className={`relative -mx-[21px] flex gap-3 px-[21px] py-1.5 ${risk ? 'bg-[#eef3fc]' : ''}`}>
      <div className="z-[1] flex w-12 flex-none flex-col items-center pt-3.5">
        {onNumber
          ? <button type="button" onClick={onNumber} aria-label={`${n}번 지도에서 보기`}
            className={`${dot} relative transition-transform active:scale-90 before:absolute before:-inset-2.5 before:content-['']`}>{n}</button>
          : <span className={dot}>{n}</span>}
        <small className={`mt-1 text-xs tabular-nums ${risk ? 'font-semibold text-[#d0604f]' : 'text-mute'}`}>{time}</small>
      </div>
      <div className={`flex min-w-0 flex-1 items-center gap-2 rounded-2xl bg-white p-4 shadow-[0_2px_10px_rgb(21_44_54/0.07)] ${row.muted ? 'opacity-55' : ''}`}>
        <div className="min-w-0 flex-1">
          <b className="block text-[16px] leading-snug">{row.title}</b>
          <small className="mt-0.5 block text-[13px] text-sub">{row.category}</small>
          {row.detail && <p className="mt-1 text-sm leading-snug">{row.detail}</p>}
        </div>
        {row.badge && <Badge tone={row.badge.tone}>{row.badge.text}</Badge>}
        {children}
      </div>
    </div>
  )
}

/** 날짜 칩을 누르면 그 날로 내려간다 */
export function Timeline({ days, renderRow, single, onNumber }: {
  days: TimelineDay[]
  single?: boolean // 하루만 보일 때: 날짜 칩·머리 없이
  renderRow?: (row: TimelineRow) => ReactNode | undefined // 지우기 확인처럼 줄을 바꿔 그릴 때
  onNumber?: (row: TimelineRow) => (() => void) | undefined // 지도에 핀이 있는 일정이면 번호를 눌러 지도로
}) {
  const jump = (key: string) => document.getElementById(`day-${key}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  return (
    <>
      {!single && days.length > 1 && (
        <nav className="-mx-[21px] mt-4 flex gap-2 overflow-x-auto px-[21px] [scrollbar-width:none]" aria-label="날짜">
          {days.map((d, k) => (
            <button key={d.key} type="button" onClick={() => jump(d.key)}
              className="min-h-9 flex-none rounded-full bg-chip px-3.5 text-[13px] font-semibold">
              day {k + 1} <span className="font-normal text-sub">{d.date}</span>
            </button>
          ))}
        </nav>
      )}
      {days.map((d, k) => (
        <section key={d.key} id={`day-${d.key}`} className="scroll-mt-4">
          {!single && <h2 className="flex items-baseline gap-1.5">day {k + 1} <span className="text-[15px] font-normal text-sub">{d.date}{d.label && ` · ${d.label}`}</span></h2>}
          <div className="relative">
            {/* 번호 점을 잇는 세로줄 */}
            <span className="absolute top-4 bottom-4 left-6 w-px bg-field" aria-hidden />
            {d.rows.map((row, n) => (
              <div key={row.key} id={`row-${row.key}`} className="scroll-mt-24 rounded-2xl">
                {n > 0 && <Gap from={d.rows[n - 1].at} to={row.at} />}
                {renderRow?.(row) ?? (
                  <Row row={row} n={n + 1} time={row.time} onNumber={onNumber?.(row)}>{row.action}</Row>
                )}
              </div>
            ))}
          </div>
        </section>
      ))}
    </>
  )
}
