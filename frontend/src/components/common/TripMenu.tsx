import { useEffect, useRef, useState } from 'react'
import { ChevronRight, UserRound } from 'lucide-react'
import { accountEmail } from '../../services/googleAuth'
import { listTrips, type TripSummary } from '../../services/api'

/** 머리말 햄버거 메뉴: 내 여행 목록. 고르면 그 여행의 일정과 루티 대화를 연다(새 여행 만들기는 루티에서) */
export function TripMenu({ current, onPick, onClose }: { current?: string; onPick: (t: TripSummary) => void; onClose: () => void }) {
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
  useEffect(() => {
    dialog.current?.showModal()
    load()
  }, [])

  return (
    <dialog ref={dialog} onClose={onClose} aria-label="내 여행"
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
      className="trip-menu fixed inset-y-0 left-[max(0px,50%-220px)] m-0 h-dvh max-h-none w-[min(82vw,320px)] overflow-y-auto overscroll-contain touch-pan-y touch-pinch-zoom bg-[#f4f6f7] p-5 text-left backdrop:mx-auto backdrop:max-w-[440px] backdrop:bg-black/40">
      <div className="flex min-h-full flex-col items-start">
        <h2 className="mt-0">내 여행</h2>
        {trips === null && <p className="sub">여행 목록을 불러오고 있어요.</p>}
        {trips === 'error' && <button type="button" className="link" onClick={load}>목록 다시 불러오기</button>}
        {Array.isArray(trips) && !trips.length && <p className="sub">아직 만든 여행이 없어요.</p>}
        {Array.isArray(trips) && trips.map((t) => {
          const here = t.id === current
          return (
            <button key={t.id} type="button" disabled={here} aria-current={here || undefined}
              className={`w-full border-b border-field py-3 text-left text-sm ${here ? 'font-bold text-chosen' : ''}`}
              onClick={() => { dialog.current?.close(); onPick(t) }}>
              {t.needs_reselection ? <>이전 예약 여행<br /><span className="sub">예약을 다시 골라 새 여행 만들기</span></>
                : <>{t.label || '이름 없는 여행'}{t.finished_at ? ' · 종료' : ''}{here ? ' · 지금 보는 여행' : ''}</>}
            </button>
          )
        })}
        <div className="mt-auto w-full pt-6">
          <a href="?account" className="flex items-center gap-3 border-t border-field py-3 text-sm">
            <UserRound size={20} aria-hidden />
            <span className="min-w-0 flex-1">
              <b className="block truncate">{email || 'Google로 로그인'}</b>
              {email && <span className="text-sub">계정 관리 및 로그아웃</span>}
            </span>
            <ChevronRight size={18} aria-hidden />
          </a>
        </div>
      </div>
    </dialog>
  )
}
