// 내 일정: 여행 전체를 격자 시간표로. 행은 한 시간, 열은 날짜. 일정이 있는 시간 행만 펼치고 빈 시간은 한 줄로 접는다
import { hhmm } from '../../services/tripView'
import { dayNo, type TimelineDay, type TimelineRow } from './Timeline'

const hourOf = (at: string, tz: string) => Number(hhmm(at, tz).slice(0, 2))

// 종류마다 파스텔 바탕 + 같은 계열 막대. 바뀐 일정은 연한 빨강 바탕과 '변경'
const BAR: Record<string, string> = {
  항공: 'bg-[#e8f0fb] before:bg-[#8fb0dc]', 렌터카: 'bg-[#efeafb] before:bg-[#b3a3dc]', 약속: 'bg-[#fbeaf0] before:bg-[#e3a3b8]',
  숙소: 'bg-[#fcf3e2] before:bg-[#e3c18a]', 이동: 'bg-[#e6f5ef] before:bg-[#8fcdb5]', 입장권: 'bg-[#edf6e6] before:bg-[#add39a]',
}
// 약속·입장권에서 이름으로 갈라져 나온 종류는 원래 종류의 색을 따른다
for (const [kind, base] of [['식당', '약속'], ['카페', '약속'], ['관람', '입장권'], ['관광', '입장권']]) BAR[kind] = BAR[base]
const CHANGED = 'bg-[#ffe9ea] before:bg-[#f0888d]'
const MUTED = 'bg-white text-sub before:bg-field ring-1 ring-line'

type Seg = { from: number; to: number; busy: boolean } // [from, to) 시

function segments(busy: Set<number>, from: number, to: number) {
  const out: Seg[] = []
  for (let h = from; h < to; h++) {
    const b = busy.has(h)
    const last = out.at(-1)
    if (last && !b && !last.busy) last.to = h + 1
    else out.push({ from: h, to: h + 1, busy: b })
  }
  return out
}

const hh = (h: number) => `${String(h).padStart(2, '0')}:00`

export function TimeGrid({ days, tz, open }: { days: TimelineDay[]; tz: string; open: (row: TimelineRow) => void }) {
  const hours = days.flatMap((d) => d.rows.map((r) => hourOf(r.at, tz)))
  const segs = segments(new Set(hours), Math.min(...hours), Math.max(...hours) + 1)
  const cols = `44px repeat(${days.length}, minmax(${days.length > 2 ? 128 : 0}px, 1fr))`

  return (
    <div className="-mx-[21px] mt-2 overflow-x-auto px-[21px] pb-1 [scrollbar-width:none]">
      <div className="grid rounded-2xl bg-white ring-1 ring-line" style={{ gridTemplateColumns: cols }}>
        {/* 날짜 머리 */}
        <span />
        {days.map((d) => (
          <div key={d.key} className="border-l border-line px-2 py-3 text-center">
            <b className={`text-sm ${d.label === '오늘' ? 'text-primary' : ''}`}>{dayNo(days, d)}일차</b>
            <small className="block text-[12px] text-sub">{d.date}{d.label && ` · ${d.label}`}</small>
          </div>
        ))}

        {segs.map((s) => [
          <div key={`t${s.from}`} className={`border-t border-line pr-2 text-right text-[12px] tabular-nums text-mute ${s.busy ? 'pt-2.5' : 'py-1.5'}`}>
            {s.busy ? hh(s.from) : s.to - s.from > 1 ? <span aria-hidden>⋮</span> : hh(s.from)}
          </div>,
          ...days.map((d) => {
            const here = d.rows.filter((r) => s.busy && hourOf(r.at, tz) === s.from)
              .sort((a, b) => Date.parse(a.at) - Date.parse(b.at))
            return (
              <div key={`${s.from}-${d.key}`} className={`flex flex-col gap-1.5 border-t border-l border-line ${s.busy ? 'p-1.5' : 'h-7'}`}>
                {here.map((r) => {
                  const changed = !r.muted && r.delayed // 확인할 일은 글자로만 알린다. 칸마다 빨강이면 종류를 알아볼 수 없다
                  const look = r.muted ? MUTED : `text-ink ${changed ? CHANGED : BAR[r.category] ?? 'bg-chip before:bg-[#b4c5ca]'}`
                  return (
                    <button key={r.key} type="button" onClick={() => open(r)} aria-label={`${hhmm(r.at, tz)} ${r.title}${r.badge ? ' · ' + r.badge.text : ''}`}
                      className={`relative overflow-hidden rounded-xl py-2 pr-2 pl-3 text-left before:absolute before:inset-y-2 before:left-1 before:w-[3px] before:rounded-full ${look}`}>
                      <small className={`flex items-center gap-1 text-[12px] font-semibold tabular-nums ${r.muted ? 'line-through' : ''}`}>
                        <span className="text-sub">{hhmm(r.at, tz)}</span>
                        {r.delayed && <span className="text-[12px] font-bold text-warn">· 변경</span>}
                      </small>
                      <b className="line-clamp-2 text-[13px] leading-snug break-keep">{r.title}</b>
                      {r.badge && <span className={`block text-[12px] font-semibold ${r.badge.tone === 'warn' ? 'text-warn' : 'text-sub'}`}>{r.badge.text}</span>}
                    </button>
                  )
                })}
              </div>
            )
          }),
        ])}
      </div>
    </div>
  )
}
