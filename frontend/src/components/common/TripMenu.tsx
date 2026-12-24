import { useEffect, useRef, useState } from 'react'
import { Check, ChevronRight, Plus, Trash2, UserRound, X, type LucideIcon } from 'lucide-react'
import { accountEmail } from '../../services/googleAuth'
import { listTrips, type TripSummary } from '../../services/api'
import { periodError, type TripPeriod } from '../../services/tripPeriod'
import { PeriodFields } from '../bookings/PeriodFields'
import { SkeletonRows, WaitButton } from './ui'

export interface MenuLink { icon: LucideIcon; label: string; onClick: () => void }

/** 머리말 메뉴: 여행 바꾸기·새 여행, 예약·연결·설정으로 가는 길, 계정을 한곳에 모은다 */
export function TripMenu({ current, trips: hasTrips, links, onPick, onDelete, onClose }: {
  current?: string; trips: boolean; links: MenuLink[]
  onPick: (t: TripSummary | string, period?: TripPeriod) => void; onDelete: (t: TripSummary) => Promise<boolean>; onClose: () => void
}) {
  const [naming, setNaming] = useState(false)
  const [title, setTitle] = useState('')
  const [period, setPeriod] = useState<TripPeriod>({ start: '', end: '' })
  const dated = !!(period.start || period.end)
  const ready = !!title.trim() && (!dated || periodError(period) === null)
  const leave = (then: () => void) => { dialog.current?.close(); then() }
  const email = accountEmail()
  const dialog = useRef<HTMLDialogElement>(null)
  const start = useRef<React.Touch | null>(null)

  function dismiss(panel: HTMLDialogElement) {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      panel.close()
      return
    }
    panel.animate([
      { transform: 'translateX(0)', clipPath: 'inset(0)' },
      { transform: 'translateX(-100%)', clipPath: 'inset(0 0 0 100%)' },
    ], { duration: 170, easing: 'ease-out', fill: 'forwards' }).onfinish = () => panel.close()
  }

  const [trips, setTrips] = useState<TripSummary[] | 'error' | null>(null)
  const load = () => {
    setTrips(null)
    listTrips().then(setTrips, () => setTrips('error'))
  }
  const [deleting, setDeleting] = useState(false)
  const [error, setError] = useState('')
  const confirming = useRef<HTMLDialogElement>(null)
  const [target, setTarget] = useState<TripSummary | null>(null)
  const ask = (t: TripSummary) => {
    setTarget(t)
    setError('')
    confirming.current?.showModal()
  }
  async function remove() {
    if (!target || deleting) return
    setDeleting(true)
    setError('')
    try {
      if (await onDelete(target)) return dialog.current?.close()
      setTrips((now) => Array.isArray(now) ? now.filter((x) => x.id !== target.id) : now)
      confirming.current?.close()
    } catch (e) {
      setError(e instanceof Error ? e.message : '여행을 삭제하지 못했어요.')
    } finally { setDeleting(false) }
  }
  useEffect(() => {
    dialog.current?.showModal()
    if (hasTrips) load()
  }, [])

  return (<>
    <dialog ref={dialog} onClose={onClose} aria-label="메뉴"
      onClick={(e) => {
        const panel = e.currentTarget
        if (e.target === panel && e.clientX >= panel.getBoundingClientRect().right) dismiss(panel)
      }}
      onTouchStart={(e) => { start.current = e.touches.length === 1 ? e.touches[0] : null }}
      onTouchCancel={() => { start.current = null }}
      onTouchEnd={(e) => {
        const origin = start.current
        start.current = null
        if (!origin) return
        const end = e.changedTouches[0]
        const left = origin.clientX - end.clientX
        if (left >= 48 && left > 1.5 * Math.abs(end.clientY - origin.clientY)) dismiss(e.currentTarget)
      }}
      className="trip-menu fixed inset-y-0 left-[max(0px,50%-220px)] m-0 h-dvh max-h-none w-[min(82vw,320px)] overflow-y-auto overscroll-contain touch-pan-y touch-pinch-zoom bg-white p-5 text-left backdrop:mx-auto backdrop:max-w-[440px] backdrop:bg-black/40">
      <div className="flex h-full flex-col">
        <div className="flex shrink-0 items-center justify-between">
          <h2 className="m-0">{hasTrips ? '내 여행' : '메뉴'}</h2>
          <button type="button" aria-label="메뉴 닫기" onClick={() => dialog.current && dismiss(dialog.current)} className="-mr-2.5 grid size-11 place-items-center rounded-full text-icon">
            <X size={20} aria-hidden />
          </button>
        </div>
        {/* 여행이 많아지면 목록 안에서만 스크롤한다. 아래 메뉴와 계정은 밀리지 않는다 */}
        {hasTrips && <section aria-label="내 여행" className={`fill -mx-2.5 mt-1 ${Array.isArray(trips) && trips.length > 2 ? 'min-h-36 overflow-y-auto' : 'shrink-0'}`}>
          {trips === null && <div className="px-2.5"><SkeletonRows text="여행 목록을 불러오고 있어요" /></div>}
          {trips === 'error' && <button type="button" className="link px-2.5" onClick={load}>목록 다시 불러오기</button>}
          {Array.isArray(trips) && !trips.length && <p className="sub px-2.5">아직 만든 여행이 없어요.</p>}
          {Array.isArray(trips) && trips.map((t) => {
            const here = t.id === current
            const [name, date] = (t.label || '이름 없는 여행').split(/ · (?=(?:\d{4}\.\d{2}\.\d{2}|날짜 미정)$)/u, 2)
            return (
              <div key={t.id} className={`flex items-center rounded-xl ${here ? 'bg-chosen-bg text-primary' : ''}`}>
                <button type="button" disabled={here || deleting} aria-current={here || undefined}
                  className="flex min-h-14 min-w-0 flex-1 items-center gap-2 px-2.5 py-2 text-left"
                  onClick={() => leave(() => onPick(t))}>
                  <span className="min-w-0 flex-1">
                    <b className="block truncate">{t.needs_reselection ? '예전에 만든 여행' : name}</b>
                    <span className="block text-[13px] font-normal text-sub tabular-nums">
                      {t.needs_reselection ? '예약을 다시 골라 새로 만들기' : [date, t.finished_at && '종료'].filter(Boolean).join(' · ')}</span>
                  </span>
                  {here && <><Check size={18} aria-hidden /><span className="sr-only">지금 보는 여행</span></>}
                </button>
                {/* 종료한 여행과 일정 기록이 없는 예전 여행은 숨김 표시를 저장할 수 없다 */}
                {t.label && !t.finished_at && <button type="button" aria-label={`${t.label} 삭제`} disabled={deleting} onClick={() => ask(t)}
                  className="grid size-11 shrink-0 place-items-center rounded-full text-icon disabled:opacity-40">
                  <Trash2 size={18} aria-hidden />
                </button>}
              </div>
            )
          })}
        </section>}
        {hasTrips && (naming ? (
          <form className="mt-2 grid shrink-0 grid-cols-2 gap-2" onSubmit={(e) => { e.preventDefault(); if (ready) leave(() => onPick(title.trim(), dated ? period : undefined)) }}>
            <input autoFocus className="field col-span-2 min-h-11" placeholder="예: 부산 여행" aria-label="새 여행 이름" maxLength={36}
              value={title} onChange={(e) => setTitle(e.target.value)} />
            <div className="col-span-2 mt-1 [&_input]:px-2"><PeriodFields value={period} onChange={setPeriod} /></div>
            <p className="sub col-span-2 m-0 text-[13px]">날짜를 아직 안 정했으면 비워 두세요.</p>
            <button type="button" className="btn" onClick={() => { setNaming(false); setTitle(''); setPeriod({ start: '', end: '' }) }}>취소</button>
            <button className="btn-main" disabled={!ready}>만들기</button>
          </form>
        ) : (
          <button type="button" onClick={() => setNaming(true)} className="flex min-h-12 shrink-0 items-center gap-2 text-sm font-semibold text-primary">
            <Plus size={18} aria-hidden /> 새 여행 만들기
          </button>
        ))}
        <nav aria-label="메뉴" className={`shrink-0 ${hasTrips ? 'mt-3 border-t border-line pt-3' : 'mt-1'}`}>
          {links.map(({ icon: Icon, label, onClick }) => (
            <button key={label} type="button" onClick={() => leave(onClick)} className="flex min-h-13 w-full items-center gap-3 text-left font-medium">
              <Icon size={20} strokeWidth={1.9} className="text-icon" aria-hidden /><span className="flex-1">{label}</span>
              <ChevronRight size={17} className="text-mute" aria-hidden />
            </button>
          ))}
        </nav>
        {hasTrips && <div className="mt-auto shrink-0 pt-6">
          <a href="?account" className="flex min-h-14 items-center gap-3 border-t border-line pt-3 text-sm">
            <UserRound size={20} strokeWidth={1.9} className="text-icon" aria-hidden />
            <span className="min-w-0 flex-1">
              <b className="block truncate">{email || 'Google로 로그인'}</b>
              {email && <span className="text-sub">계정 · 로그아웃</span>}
            </span>
            <ChevronRight size={17} className="text-mute" aria-hidden />
          </a>
        </div>}
      </div>
    </dialog>
    <dialog ref={confirming} aria-labelledby="delete-title" onCancel={(e) => { if (deleting) e.preventDefault() }}
      className="fixed inset-0 m-auto w-[min(92vw,360px)] rounded-3xl bg-white p-5 text-ink shadow-xl backdrop:bg-black/40">
      <h2 id="delete-title" className="m-0">이 여행을 삭제할까요?</h2>
      <p className="mt-3 rounded-xl bg-surface px-3.5 py-3 text-sm font-semibold break-words">{target?.label}</p>
      <p className="sub mt-3 text-sm">목록에서 바로 사라지고 다시 열 수 없어요. 실제 예약은 취소되지 않아요.</p>
      {error && <p role="alert" className="mt-3 text-sm text-warn">{error}</p>}
      <div className="mt-5 flex gap-2">
        <button type="button" autoFocus className="btn flex-1" disabled={deleting} onClick={() => confirming.current?.close()}>취소</button>
        <WaitButton className="btn-main flex-1 bg-warn" busy={deleting} onClick={() => void remove()}>{deleting ? '삭제하고 있어요' : '삭제'}</WaitButton>
      </div>
    </dialog>
  </>)
}
