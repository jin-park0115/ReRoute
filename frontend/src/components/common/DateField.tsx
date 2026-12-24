import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { CalendarDays, ChevronLeft, ChevronRight, X } from 'lucide-react'
import { addDays, addMonths, dateLabel, monthDay, monthOf, nights, WEEKDAYS } from '../../services/calendar'
import { periodError, pickPeriod, type TripPeriod } from '../../services/tripPeriod'
import { dayKey } from '../../services/tripView'

interface Props {
  title: string // 달력 창의 제목
  value: TripPeriod // 하루만 고르는 칸은 start만 쓴다
  range?: boolean // 가는 날과 오는 날을 이어서 고른다
  min?: string
  max?: string
  onChange: (p: TripPeriod) => void
}

/** 날짜 칸. 누르면 아래에서 달력이 올라온다. 기기마다 모양이 다른 기본 달력 대신 쓴다 */
export function DateField({ label, className = '', ...props }: Props & { label: string; className?: string }) {
  const [open, setOpen] = useState(false)
  const { value, range } = props
  const text = range ? value.end && `${monthDay(value.start)} ~ ${monthDay(value.end)}` : value.start && dateLabel(value.start)
  return (
    <div className={`text-sm font-semibold ${className}`}>
      {label}
      {/* 사파리는 눌린 버튼에 초점을 주지 않는다. 직접 주지 않으면 달력을 닫을 때 앞서 쓰던 글자 칸으로 돌아가 키보드가 뜬다 */}
      <button type="button" aria-haspopup="dialog" aria-label={`${label}, ${text || '고르지 않음'}`}
        onClick={(e) => { e.currentTarget.focus({ focusVisible: !e.detail }); setOpen(true) }} // detail 0은 키보드로 누른 것
        className="field mt-1.5 flex items-center justify-between gap-2 py-2 text-left">
        <span className={text ? 'tabular-nums' : 'text-mute'}>{text || '날짜를 골라 주세요'}</span>
        <CalendarDays size={18} className="flex-none text-icon" aria-hidden />
      </button>
      {open && <DateSheet {...props} onClose={() => setOpen(false)} />}
    </div>
  )
}

export function DateSheet({ title, value, range, min = '', max = '', onChange, onClose }: Props & { onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const today = dayKey(new Date().toISOString(), Intl.DateTimeFormat().resolvedOptions().timeZone)
  const clamp = (d: string) => (min && d < min ? min : max && d > max ? max : d)
  const [draft, setDraft] = useState(value)
  const [cursor, setCursor] = useState(() => clamp(value.start || today)) // 보이는 달과 키보드로 고를 날짜
  const refocus = useRef(true) // 열 때와 키보드로 옮길 때만 그 날짜로 초점을 보낸다
  const ring = useRef(false) // 초점 테두리는 키보드로 쓸 때만 보인다. 사파리는 손가락으로 열어도 그려서 오늘 표시와 겹친다

  useEffect(() => {
    ring.current = !!document.activeElement?.matches(':focus-visible')
    dialog.current?.showModal()
  }, [])
  useEffect(() => {
    if (!refocus.current) return
    refocus.current = false
    dialog.current?.querySelector<HTMLElement>('[data-cursor]')?.focus({ focusVisible: ring.current })
  }, [cursor])

  // 브라우저의 닫힘 알림은 늦게 올 수 있다. 기다리면 닫자마자 다시 누른 것이 무시된다
  const close = () => { dialog.current?.close(); onClose() }
  const done = (p: TripPeriod) => { onChange(p); close() }
  const pick = (day: string) => {
    if (!range) return done({ start: day, end: '' })
    setCursor(day)
    setDraft(pickPeriod(draft, day))
  }
  const onKeyDown = (e: KeyboardEvent) => {
    const days = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key]
    const months = { PageUp: -1, PageDown: 1 }[e.key]
    if (!days && !months) return
    e.preventDefault()
    const to = clamp(days ? addDays(cursor, days) : addMonths(cursor, months!))
    if (to === cursor) return
    refocus.current = ring.current = true
    setCursor(to)
  }

  const month = `${+cursor.slice(0, 4)}년 ${+cursor.slice(5, 7)}월`
  const { blank, days } = monthOf(cursor)
  const { start, end } = draft
  const error = start && end ? periodError(draft) : null
  const arrow = 'grid size-11 place-items-center rounded-full text-icon disabled:opacity-30'
  return (
    // React는 안쪽 창의 닫힘과 손가락 밀기를 바깥 창에도 알린다. 막지 않으면 메뉴까지 닫힌다
    <dialog ref={dialog} aria-label={title} onClose={(e) => { e.stopPropagation(); onClose() }}
      onCancel={(e) => e.stopPropagation()} onTouchStart={(e) => e.stopPropagation()}
      onClick={(e) => {
        const box = e.currentTarget.getBoundingClientRect()
        if (e.target === e.currentTarget && (e.clientY < box.top || e.clientX < box.left || e.clientX > box.right)) close()
      }}
      className="connection-sheet fixed inset-x-0 top-auto bottom-0 mx-auto mb-0 max-h-[92dvh] w-full max-w-[440px] overflow-y-auto overscroll-contain rounded-t-3xl bg-white px-5 pt-3 pb-[max(20px,env(safe-area-inset-bottom))] font-normal text-ink backdrop:mx-auto backdrop:max-w-[440px] backdrop:bg-black/40">
      <div className="flex items-center justify-between">
        <h2 className="m-0 text-lg">{title}</h2>
        <button type="button" aria-label="달력 닫기" className="-mr-2.5 grid size-11 place-items-center rounded-full text-icon" onClick={close}>
          <X size={20} aria-hidden />
        </button>
      </div>
      {range && <p aria-live="polite" className={`m-0 min-h-5 text-sm tabular-nums ${error ? 'text-warn' : 'text-sub'}`}>
        {error ?? (!start ? '가는 날을 골라 주세요' : !end ? `${dateLabel(start)} 출발 · 오는 날을 골라 주세요`
          : `${dateLabel(start)} ~ ${dateLabel(end)} · ${nights(start, end)}`)}
      </p>}
      <div className="mt-2 flex items-center justify-between">
        <button type="button" aria-label="이전 달" className={arrow} disabled={!!min && cursor.slice(0, 7) <= min.slice(0, 7)}
          onClick={() => setCursor(clamp(addMonths(cursor, -1)))}><ChevronLeft size={22} aria-hidden /></button>
        <b aria-live="polite" className="tabular-nums">{month}</b>
        <button type="button" aria-label="다음 달" className={arrow} disabled={!!max && cursor.slice(0, 7) >= max.slice(0, 7)}
          onClick={() => setCursor(clamp(addMonths(cursor, 1)))}><ChevronRight size={22} aria-hidden /></button>
      </div>
      <div aria-hidden className="grid grid-cols-7 py-1.5 text-center text-xs text-mute">{WEEKDAYS.map((w) => <span key={w}>{w}</span>)}</div>
      {/* 여섯 줄 높이를 잡아 둔다. 달마다 줄 수가 달라도 화살표가 손가락 밑에서 움직이지 않는다 */}
      <div role="group" aria-label={month} onKeyDown={onKeyDown} className="grid min-h-[284px] grid-cols-7 content-start gap-y-1">
        {days.map((day, i) => {
          const from = day === start, to = day === end
          const band = end && start !== end && day >= start && day <= end
          return (
            <button key={day} type="button" data-cursor={day === cursor || undefined} tabIndex={day === cursor ? 0 : -1}
              disabled={(!!min && day < min) || (!!max && day > max)} aria-pressed={from || to} aria-current={day === today ? 'date' : undefined}
              aria-label={`${day.slice(0, 4)}년 ${dateLabel(day)}${range && from ? ', 가는 날' : ''}${range && to ? ', 오는 날' : ''}`}
              style={i ? undefined : { gridColumnStart: blank + 1 }} onClick={() => pick(day)}
              className="group relative h-11 text-[15px] font-medium tabular-nums outline-none disabled:opacity-35">
              {band && <span className={`absolute inset-y-0.5 bg-chosen-bg ${from ? 'left-1/2' : 'left-0'} ${to ? 'right-1/2' : 'right-0'}`} />}
              <span className={`relative mx-auto grid size-10 place-items-center rounded-full outline-primary group-focus-visible:outline-2 ${from || to ? 'bg-primary font-bold text-white outline-offset-1'
                : `-outline-offset-2 ${day === today ? 'border border-primary' : ''} ${day < today && !band ? 'text-mute' : ''}`}`}>{+day.slice(8)}</span>
            </button>
          )
        })}
      </div>
      {range && <button type="button" className="primary mt-3" disabled={!start || !end || !!error} onClick={() => done(draft)}>이 날짜로 정하기</button>}
      {range && value.start && <button type="button" className="link w-full text-center text-sub" onClick={() => done({ start: '', end: '' })}>날짜 지우기</button>}
    </dialog>
  )
}
