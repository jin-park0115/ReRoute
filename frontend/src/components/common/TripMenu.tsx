import { useEffect, useRef, useState } from 'react'
import { listTrips, type TripSummary } from '../../services/api'

/** 머리말 햄버거 메뉴: 내 여행 목록. 고르면 그 여행의 일정과 루티 대화를 연다(새 여행 만들기는 루티에서) */
export function TripMenu({ current, onPick, onClose }: { current?: string; onPick: (t: TripSummary) => void; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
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
      className="trip-menu fixed inset-y-0 left-[max(0px,50%-220px)] m-0 h-dvh max-h-none w-[min(82vw,320px)] overflow-y-auto bg-white p-5 text-left backdrop:mx-auto backdrop:max-w-[440px] backdrop:bg-black/40">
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
      <button type="button" className="link mt-4" onClick={() => dialog.current?.close()}>닫기</button>
    </dialog>
  )
}
