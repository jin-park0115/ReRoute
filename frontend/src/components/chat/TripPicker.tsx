import { Check, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { listTrips, type OnboardingTrip, type TripSummary } from '../../services/api'
import { SkeletonRows } from '../common/ui'

/** 다른 여행 이야기로 보일 때만 어느 여행인지 묻는다. 여행을 바꾸는 곳은 머리말 메뉴다 */
export function TripPicker({ trip, suggestion, onPick, onReselect, onClose, onList }: {
  trip: OnboardingTrip; suggestion: string
  onReselect: (id: string) => void
  onPick: (target: TripSummary | string | null) => void; onClose: () => void; onList: (labels: string[]) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [trips, setTrips] = useState<TripSummary[]>([])
  const [failed, setFailed] = useState(false)
  const [title, setTitle] = useState('')
  const [loading, setLoading] = useState(false)
  const refresh = () => {
    setLoading(true)
    setFailed(false)
    listTrips().then(rows => {
      setTrips(rows)
      onList(rows.map(row => row.label || ''))
    }, () => setFailed(true)).finally(() => setLoading(false))
  }
  useEffect(refresh, [trip.instance_id])
  useEffect(() => {
    if (suggestion) {
      setTitle(suggestion)
      dialog.current?.showModal()
    }
  }, [suggestion])
  const pick = (target: TripSummary | string | null) => {
    dialog.current?.close()
    if (target && typeof target !== 'string' && target.needs_reselection) onReselect(target.id)
    else onPick(target)
  }

  // 여행 ID는 보여 주지 않는다. 이름이 같은 여행이 여럿일 때만 구분용으로 앞 4자리
  const named = (label: string | null | undefined, id?: string | null) =>
    (label || '내 여행') + (id && trips.filter(row => row.label === label).length > 1 ? ` · ${id.slice(0, 4)}` : '')

  const current = named(trip.label, trip.instance_id)
  const others = trips.filter(row => row.id !== trip.instance_id && !row.finished_at)
  return (
    <dialog ref={dialog} onClose={onClose} aria-label="여행 선택"
      onClick={e => { if (e.target === e.currentTarget) e.currentTarget.close() }}
      className="fixed inset-0 m-auto max-h-[80dvh] w-[min(92vw,400px)] overflow-y-auto rounded-3xl bg-white text-left text-ink shadow-xl backdrop:bg-black/40">
      <div className="p-5">
        <div className="flex items-center justify-between">
          <h2 className="m-0">어느 여행 이야기인가요?</h2>
          <button type="button" aria-label="닫기" className="-mr-2.5 grid size-11 place-items-center rounded-full text-icon" onClick={() => dialog.current?.close()}><X size={20} aria-hidden /></button>
        </div>
        <p className="sub mt-0">아직 보내지 않았어요. 여행을 고르면 그 여행의 대화로 보내요.</p>
        <div className="mt-2 divide-y divide-line">
          <button type="button" className="flex min-h-14 w-full items-center gap-2 py-2 text-left" onClick={() => pick(null)}>
            <span className="min-w-0 flex-1"><b className="block">{current}</b>
              <span className="text-[13px] font-normal text-sub">지금 여행에 그대로 보내기</span></span>
            <Check size={18} className="text-primary" aria-hidden /><span className="sr-only">지금 여행</span>
          </button>
          {others.map(row =>
            <button key={row.id} type="button" className="block min-h-14 w-full py-2 text-left" onClick={() => pick(row)}>
              <b className="block">{row.needs_reselection ? '예전에 만든 여행' : named(row.label, row.id)}</b>
              {row.needs_reselection && <span className="text-[13px] font-normal text-sub">예약을 다시 골라 새로 만들기</span>}
            </button>)}
        </div>
        {loading && <SkeletonRows text="여행 목록을 불러오고 있어요" />}
        {failed && <button type="button" className="link" onClick={refresh}>목록 다시 불러오기</button>}
        <form className="mt-4 flex gap-2" onSubmit={e => { e.preventDefault(); if (title.trim()) pick(title.trim()) }}>
          <input className="field flex-1" placeholder="새 여행 이름" aria-label="새 여행 이름"
            maxLength={36} value={title} onChange={e => setTitle(e.target.value)} />
          <button className="btn-main shrink-0" disabled={!title.trim()}>만들고 보내기</button>
        </form>
      </div>
    </dialog>
  )
}
