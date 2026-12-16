import type { ChatMessage } from '../../types/records'
import { Badge, Evidence } from '../common/ui'
import { FlightBooking } from '../flight/FlightBooking'

interface Props {
  chat: ChatMessage[]
  kakaoCards?: string[]
  watchRoom?: string
  watchingPending?: boolean
  tz: string
  heldAt: number | null // 409로 바뀌지 않았다는 답의 위치
  busy: boolean
  onConfirm: (cardId: string, ok: boolean) => void
}

/** 서버의 대화 기록(trip.chat)을 그대로 그린다. 카톡 약속은 서버가 유효하다고 표시한 카드만 확인할 수 있다 */
export function ChatLog({ chat, kakaoCards, watchingPending, watchRoom, tz, heldAt, busy, onConfirm }: Props) {
  return chat.map((m, i) => {
    if (m.role === 'user') return <UserBubble key={i} text={m.text} />
    const open = m.card?.kakao_id ? kakaoCards?.includes(m.card.card_id)
      : !!m.card && i === chat.length - 1 && (m.card.action.type !== 'kakao_start' || watchingPending)
    return (
      <div key={i} className="box mr-8 rounded-tl-md">
        {m.card && (
          <div className="mb-2 flex flex-wrap gap-1.5">
            <Badge tone={open ? 'warn' : 'neutral'}>{open ? '확인 필요' : chat[i + 1]?.role === 'assistant' ? '처리한 카드' : '지난 카드'}</Badge>
            {m.card.action.type === 'vendor_request' && <Badge tone="neutral">시연용 모의 발송</Badge>}
          </div>
        )}
        {i === heldAt && <div className="mb-2"><Badge>바뀌지 않음</Badge></div>}
        {open && m.card?.action.type === 'kakao_start' && (
          <p className="mb-2 break-all font-semibold">감지할 방 · {watchRoom}</p>
        )}
        <p className="whitespace-pre-line break-words">{m.text}</p>
        {open && (
          <div className="mt-3 flex gap-2">
            {m.card!.buttons.map((label, k) => (
              <button key={label} type="button" disabled={busy} onClick={() => onConfirm(m.card!.card_id, k === 0)}
                className={`min-h-11 flex-1 rounded-xl px-3 disabled:opacity-45 ${k === 0 ? 'bg-primary text-white' : 'border border-field bg-white'}`}>
                {label}
              </button>
            ))}
          </div>
        )}
        {!!m.citations?.length && (
          <Evidence summary={`출처 ${m.citations.length}개`} quotes={m.citations}
            sources={Object.fromEntries(m.citations.map((c) => [c.source_record_id, { label: c.label }]))} />
        )}
        {m.booking_card && <FlightBooking card={m.booking_card} tz={tz} />}
      </div>
    )
  })
}

export function UserBubble({ text }: { text: string }) {
  return (
    <div className="mt-4 flex justify-end">
      <p className="max-w-[85%] rounded-[18px] rounded-tr-md bg-primary px-4 py-3 break-words whitespace-pre-line text-white">
        <span className="sr-only">내 말: </span>{text}
      </p>
    </div>
  )
}
