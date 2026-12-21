import { useEffect, useRef, useState } from 'react'
import { listTrips, type OnboardingTrip, type TripSummary } from '../../services/api'

export function TripPicker({ trip, suggestion, busy, onPick, onReselect, onClose, onList }: {
  trip: OnboardingTrip; suggestion: string; busy: boolean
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
  const [name, date] = current.split(/ · (?=\d{4}\.\d{2}\.\d{2})/u, 2)

  return <>
    <button type="button" title={current} className="min-h-11 min-w-0 rounded-xl py-1.5 text-left text-[15px] font-bold leading-tight text-chosen"
      disabled={busy} onClick={() => { setTitle(''); refresh(); dialog.current?.showModal() }}>
      <span className="flex items-center gap-1">
        <span className="line-clamp-2 break-words">{name}</span><span aria-hidden>▾</span>
      </span>
      {date && <span className="mt-0.5 block text-xs font-normal tabular-nums text-sub">{date}</span>}
    </button>
    <dialog ref={dialog} onClose={onClose} aria-label="여행 선택"
      className="fixed inset-0 m-auto max-h-[80dvh] w-[min(92vw,400px)] overflow-y-auto rounded-3xl bg-white p-5 text-left shadow-xl backdrop:bg-black/40">
      <h2>{suggestion ? '어느 여행 이야기인가요?' : '내 여행'}</h2>
      <p className="sub">{suggestion ? '아직 보내지 않았어요. 여행을 고르면 그곳에만 보내요.' : '일정과 루티 대화를 함께 불러와요.'}</p>
      <button className="mt-3 w-full rounded-xl bg-chosen-bg p-3 text-left text-chosen" onClick={() => pick(null)}>
        {named(trip.label, trip.instance_id)}<br /><b>{suggestion ? '이 여행에 그대로 보내기' : '현재 여행'}</b>
      </button>
      {loading && <p className="sub">여행 목록을 불러오고 있어요.</p>}
      {failed && <button className="link" onClick={refresh}>목록 다시 불러오기</button>}
      {trips.filter(row => row.id !== trip.instance_id && (!suggestion || !row.finished_at)).map(row =>
        <button key={row.id} className="w-full border-b border-field py-3 text-left text-sm" onClick={() => pick(row)}>
          {row.needs_reselection
            ? <>이전 예약 여행<br /><b>예약을 다시 선택해 새 여행 만들기</b></>
            : <>{named(row.label, row.id)} {row.finished_at ? '· 종료' : ''}</>}
        </button>)}
      <form className="mt-4 flex gap-2" onSubmit={e => { e.preventDefault(); if (title.trim()) pick(title.trim()) }}>
        <input className="min-w-0 flex-1 rounded-xl border border-field px-3" placeholder="새 여행 이름" aria-label="새 여행 이름"
          maxLength={36} value={title} onChange={e => setTitle(e.target.value)} />
        <button className="rounded-xl bg-primary p-3 text-sm text-white disabled:opacity-50" disabled={!title.trim()}>
          {suggestion ? '만들고 보내기' : '새 여행 만들기'}
        </button>
      </form>
      <button className="link mt-4" onClick={() => dialog.current?.close()}>취소</button>
    </dialog>
  </>
}
