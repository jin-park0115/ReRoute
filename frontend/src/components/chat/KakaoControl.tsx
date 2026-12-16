import { useState, type FormEvent } from 'react'
import { MessageCircle, Square } from 'lucide-react'
import type { KakaoWatch } from '../../types/records'

interface Props {
  watch: KakaoWatch
  busy: boolean
  send: (text: string) => void
}

/** 서버가 지정한 한 방만 표시한다. 다른 방 목록을 가져오지 않는다. */
export function KakaoControl({ watch, busy, send }: Props) {
  const [editing, setEditing] = useState(false)
  const [title, setTitle] = useState('')
  const active = watch.status === 'active'
  const pending = watch.status === 'pending'
  const label = { idle: '카톡 일정 감지', pending: '감지 시작 전', active: '카톡 감지 중', stopped: '감지 중지됨', error: '감지 중단됨' }[watch.status]

  function select(e: FormEvent) {
    e.preventDefault()
    if (!busy && title.trim()) {
      send('카톡 채팅방 지정: ' + title.trim())
      setTitle('')
      setEditing(false)
    }
  }

  return (
    <section className="box" aria-label="카카오톡 자동 감지">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <b className="flex items-center gap-2 text-sm"><MessageCircle size={16} aria-hidden />{label}</b>
          {watch.room && <p className="mt-1 break-all font-semibold">«{watch.room}»</p>}
        </div>
        {active || pending ? (
          <button type="button" disabled={busy} onClick={() => send('카톡 자동 감지 중지')}
            className="flex min-h-11 shrink-0 items-center gap-1 rounded-xl border border-field px-3 text-sm">
            <Square size={13} aria-hidden />{active ? '감지 중지' : '지정 취소'}
          </button>
        ) : (
          <button type="button" className="link min-h-11 shrink-0" disabled={busy}
            aria-expanded={editing} onClick={() => setEditing(!editing)}>{editing ? '닫기' : '방 지정'}</button>
        )}
      </div>
      {active && <p className="sub">
        {watch.checked_at && <>마지막 확인 {new Date(watch.checked_at).toLocaleTimeString('ko-KR')} · </>}
        8초마다 확인해요. 다른 화면으로 이동해도 서버에서 계속 읽어요.
      </p>}
      {pending && <p className="sub">아래 카드에서 시작하면 그 뒤에 온 메시지만 확인해요.</p>}
      {watch.notice && <p className="sub text-warn">{watch.notice}</p>}
      {editing && !active && !pending && (
        <form className="mt-2" onSubmit={select}>
          <label htmlFor="kakao-room" className="sub">PC 카톡에서 방을 별도 창으로 열고 정확한 제목을 입력해 주세요.</label>
          <div className="mt-2 flex items-center gap-2">
            <input id="kakao-room" maxLength={100} value={title} onChange={(e) => setTitle(e.target.value)}
              className="min-h-11 min-w-0 flex-1 rounded-xl border border-field px-3" placeholder="예) 제주 여행" />
            <button type="submit" className="min-h-11 shrink-0 rounded-xl bg-primary px-3 text-white disabled:opacity-50"
              disabled={busy || !title.trim()}>확인 요청</button>
          </div>
        </form>
      )}
    </section>
  )
}
