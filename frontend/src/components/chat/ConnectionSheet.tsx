import { useRef, useState, type ReactNode } from 'react'
import { Link2, X } from 'lucide-react'
import type { OnboardingTrip } from '../../services/api'
import { GmailNotice } from '../bookings/GmailNotice'
import { Connections, connectionStatus } from './Connections'

export function ConnectionSheet({ trip, onUpdate, children, error, onBookings }: {
  trip: OnboardingTrip
  onUpdate?: (trip: OnboardingTrip) => void
  children: ReactNode
  error: string | null
  onBookings: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [gmailAlert, setGmailAlert] = useState(false)
  const attention = (trip.gmail_monitor && gmailAlert) || trip.slack?.error
  return <>
    <button type="button" aria-haspopup="dialog" aria-label={attention ? '연결 관리, 확인 필요' : '연결 관리'}
      className="relative ml-auto grid size-11 shrink-0 place-items-center rounded-full text-icon"
      onClick={() => dialog.current?.showModal()}>
      <Link2 size={21} aria-hidden />
      {attention && <span className="absolute top-2 right-2 size-2 rounded-full bg-orange-500 ring-2 ring-white" />}
    </button>
    {/* 닫혀 있어도 감지 상태를 계속 갱신한다. */}
    <dialog ref={dialog} aria-label="연결 관리"
      onClick={e => { if (e.target === e.currentTarget && e.clientY < e.currentTarget.getBoundingClientRect().top) e.currentTarget.close() }}
      className="connection-sheet fixed inset-x-0 top-auto bottom-0 mx-auto mb-0 max-h-[85dvh] w-full max-w-[440px] overflow-y-auto overscroll-contain rounded-t-3xl bg-white px-5 pb-[max(24px,env(safe-area-inset-bottom))] text-ink backdrop:mx-auto backdrop:max-w-[440px] backdrop:bg-black/40">
      <div className="sticky top-0 z-10 flex items-center justify-between bg-white pt-3 pb-1">
        <h2 className="mt-0">연결 관리</h2>
        <button type="button" aria-label="연결 관리 닫기" className="grid size-11 place-items-center text-icon" onClick={() => dialog.current?.close()}>
          <X size={20} aria-hidden />
        </button>
      </div>
      {trip.gmail_monitor ? <GmailNotice compact inSheet monitor={trip.gmail_monitor} tripId={trip.instance_id}
        onUpdate={onUpdate} onAttention={setGmailAlert} /> :
        <button type="button" className="link min-h-11" onClick={onBookings}>Gmail에서 예약 불러오기</button>}
      <Connections status={connectionStatus(trip)} trip={trip} onUpdate={onUpdate} />
      {error && <p role="alert" className="text-sm text-warn">{error}</p>}
      {children}
    </dialog>
  </>
}
