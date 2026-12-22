import type { SlackNotice } from '../../services/api'
import { approveLabel, NoticeFacts } from './SlackPanel'
import { Emphasis } from './Emphasis'
import { Fragment, useState, type ReactNode, type Ref } from 'react'
import { dayLabel, hhmm } from '../../services/tripView'
import type { ChatMessage, HotelCheckin } from '../../types/records'
import { plainReply } from '../../services/plainText'
import { splitReply, type Part } from '../../services/chatText'
import { prepareReply, ReplyBody } from './ReplyBody'
import { Badge, Evidence } from '../common/ui'
import { FlightBooking } from '../flight/FlightBooking'

interface Props {
  animateLatest?: boolean
  chat: ChatMessage[]
  /** 아직 답하지 않은 Slack 변경. 같은 카드를 물은 말에 근거를 붙이고, 뒤에 다른 말을 해도 누를 수 있게 둔다 */
  notices?: SlackNotice[]
  /** 그 말 바로 앞에 놓일 바깥 소식 */
  before?: (at: number) => ReactNode
  /** 말하기 예시를 누르면 입력창에 넣는다. 바로 보내지는 않는다 */
  onExample?: (text: string) => void
  tz: string
  heldAt: number | null // 409로 바뀌지 않았다는 답의 위치
  busy: boolean
  replyAnchor?: Ref<HTMLDivElement>
  onChoose?: (text: string, pick: { card_id: string; choice: number }) => void
  onConfirm: (cardId: string, ok: boolean) => void
}

const externalPlaceholder = '외부 자료를 확인했어요. 자세한 내용은 원본에서 다시 확인해 주세요.'

function isSlackSetup(text: string) {
  return text === 'Slack 계정이 연결됐어요. 그룹 DM을 선택하고 감지 시작을 눌러 주세요.'
    || text.includes('에서 읽을 범위를 선택하고 감지 시작을 눌러 주세요.')
    || (text.includes(' 감지를 시작했어요. 조회 범위는 ‘') && text.endsWith('’예요.'))
}

/** 화면에 보이는 대화가 있는지. 연결 안내처럼 숨기는 글만 있으면 루티가 인사한다 */
export const hasTalk = (chat: ChatMessage[]) => chat.some(m => m.card || (m.text !== externalPlaceholder && !isSlackSetup(m.text)))


/** 답하기 전에 같은 질문이 새 카드로 다시 왔다: 마지막 것만 보여 준다 */
export function askedAgain(chat: ChatMessage[], i: number) {
  if (chat[i].role === 'user' || !(chat[i].card || chat[i].historical_card)) return false
  for (const m of chat.slice(i + 1)) {
    if (m.role === 'user' || !(m.card || m.historical_card)) return false
    if (m.text === chat[i].text) return true
  }
  return false
}

/** 확인 카드는 서버 기록의 마지막 말일 때만 누를 수 있다 */
export function ChatLog({ animateLatest, chat, tz, heldAt, busy, onConfirm, onChoose, onExample, replyAnchor, notices, before }: Props) {
  const said = chat.map((m, i) => {
    if (m.text === externalPlaceholder) return null
    if (askedAgain(chat, i)) return null
    if (m.role === 'user') return <UserBubble key={i} text={m.text} />
    if (!m.card && i !== heldAt && isSlackSetup(m.text)) return null
    // 이전 서버의 불완전한 카드는 본문만 보여 준다. 택시 선택 전에는 빈 버튼 목록이 정상이다.
    const card = m.card?.card_id && m.card.action?.type && Array.isArray(m.card.buttons)
      && m.card.buttons.every(label => typeof label === 'string' && label.trim())
      && (m.card.buttons.length || m.card.action.type === 'airport_taxi') ? m.card : null
    const notice = card && notices?.find(n => n.card?.card_id === card.card_id)
    const open = !!card && (i === chat.length - 1 || !!notice)
    const rejectId = card?.action.type === 'user_approved' && card.reject_card_id
    const taxi = card?.action.type === 'airport_taxi'
    const choosing = open && !!onChoose && (taxi || card.action.type === 'weather_choice') && !!card.choices?.length
    const body = card ? { text: m.text } : prepareReply(m)
    const reply = splitReply(choosing ? body.text : plainReply(body.text), choosing ? card.choices : undefined, card?.action.index)
    return (
      <div key={i} ref={((taxi && open) || (animateLatest && i === chat.length - 1)) ? replyAnchor : undefined} className={(animateLatest && i === chat.length - 1 ? 'fade-in motion-reduce:animate-none! ' : '') + (card ? 'box scroll-mt-36' : 'mt-4 scroll-mt-36 min-w-0')}>
        {m.historical_card && <Badge tone="neutral">지난 안내</Badge>}
        {m.card && !card && i === chat.length - 1 && (
          <p role="status" className="mb-2 text-sm text-warn">확인 버튼을 불러오지 못했어요. 루티에게 다시 요청해 주세요.</p>
        )}
        {card && (
          <div className="mb-2 flex flex-wrap gap-1.5">
            <Badge tone={open ? 'warn' : 'neutral'}>{open ? '확인해 주세요' : chat[i + 1]?.role === 'assistant' && heldAt !== i + 1 ? '처리했어요' : '지난 안내'}</Badge>
            {card.action.type === 'vendor_request' && <Badge tone="neutral">실제로 보내지 않아요</Badge>}
          </div>
        )}
        {i === heldAt && <div className="mb-2"><Badge>바뀌지 않았어요</Badge></div>}
        {!card ? <ReplyBody onExample={onExample} checkin={body.checkin} booking={body.booking} lines={reply.lines} /> : <div className="space-y-1 break-words">
          {reply.lines.map((parts, k) => (
            <p key={k} className={k === 0 && card ? 'text-base font-semibold' : undefined}><Line parts={parts} edit={card.action.type === 'move_items' || (k === 0 && card.action.type === 'edit_item')} /></p>
          ))}
        </div>}
        {notice && <NoticeFacts notice={notice} />}
        {choosing && (
          <div role="group" aria-label={taxi ? '공항 택시 견적 선택' : '날씨 대안 선택'} className="mt-2 flex flex-col gap-2">
            {card!.choices!.map((label, n) => (
              <button key={n} type="button" disabled={busy || n === m.card?.action.index}
                aria-pressed={taxi ? undefined : n === m.card?.action.index} onClick={() => onChoose!(`${n + 1}번`, { card_id: card!.card_id, choice: n })}
                className="min-h-12 rounded-[13px] bg-white px-4 py-3 text-left ring-1 ring-field aria-pressed:bg-chosen-bg aria-pressed:text-primary aria-pressed:ring-2 aria-pressed:ring-primary disabled:opacity-100">
                {n === m.card?.action.index ? '✓ ' : ''}{n + 1}. {label}
                {reply.details[n]?.map((d, k) => <span key={k} className="mt-0.5 block text-sm text-sub">{d}</span>)}
              </button>
            ))}
          </div>
        )}
        {!!card?.travel_options?.length && (
          <ol aria-label="이동 대안" className="mt-3 space-y-2 text-sm">
            {card.travel_options.map((option, index) => (
              <li key={index} className={`rounded-2xl bg-white p-4 ${option.recommended ? 'ring-2 ring-primary' : ''}`}>
                <span className="flex justify-between gap-2"><b className="text-base">{index + 1}. {option.name}</b> {option.recommended && <Badge tone="ok">추천</Badge>}</span>
                <dl className="my-2 grid grid-cols-[auto_1fr] gap-x-2 gap-y-1 tabular-nums [&_dd]:text-right [&_dd]:font-bold">
                  <dt>추가 비용</dt><dd>{option.cost.toLocaleString('ko-KR')}원</dd>
                  <dt>도착 예상</dt><dd>{localTime(option.arrive, tz)}</dd>
                </dl>
                <p className="sub">{option.reason}</p>
              </li>
            ))}
          </ol>
        )}
        {card?.travel && <TravelDetails details={card.travel} tz={tz} open={open} />}
        {card?.hotel_checkin && (
          <HotelCheckinDetails key={card.card_id} details={card.hotel_checkin} tz={tz} open={open} busy={busy} />
        )}
        {open && (
          <div className={rejectId ? 'mt-3 grid gap-2' : 'mt-3 flex gap-2'}>
            {taxi && !card.buttons.length && <button type="button" disabled={busy} onClick={() => onConfirm(card.card_id, false)}
              className="btn flex-1">취소</button>}
            {card.buttons.map((label, k) => (
              <button key={label} type="button" disabled={busy || (k === 0 && card.action.type === 'weather_choice' && card.action.index == null)} onClick={() => onConfirm(card.card_id, k === 0)}
                className={`flex-1 ${k === 0 ? 'btn-main' : 'btn'}`}>
                {k > 0 ? label : notice ? approveLabel(notice) : confirmLabel(card, label)}
              </button>
            ))}
            {rejectId && (
              <button type="button" disabled={busy} onClick={() => onConfirm(rejectId, true)}
                className="btn row-start-2">
                추천 거절하기
              </button>
            )}
          </div>
        )}
        {!!reply.notes.length && (
          <div className="mt-2 space-y-0.5 text-xs text-sub">
            {reply.notes.map((note, k) => <p key={k}>{note}</p>)}
          </div>
        )}
        {m.did && <p className="mt-2 text-xs text-sub">{m.did}</p>}
        {!!m.citations?.length && (
          <Evidence summary={`출처 ${m.citations.length}개`} quotes={m.citations} steps={body.steps}
            sources={Object.fromEntries(m.citations.map((c) => [c.source_record_id, { label: c.label.replace(/^ReRoute 예제 데이터 가정(?:\(.*\))?$/, '일반적인 이용 안내(예시)') }]))} />
        )}
        {m.booking_card && <FlightBooking card={m.booking_card} tz={tz} />}
      </div>
    )
  })
  if (!before) return said
  return <>{said.map((line, i) => <Fragment key={i}>{before(i)}{line}</Fragment>)}{before(chat.length)}</>
}

function Line({ parts, edit }: { parts: Part[]; edit: boolean }) {
  if (edit && parts.length === 1 && typeof parts[0] === 'string') {
    const change = /^(.+): ((?:\d\d\/\d\d )?\d\d:\d\d) → ((?:\d\d\/\d\d )?\d\d:\d\d)\.(.*)$/.exec(parts[0])
    if (change) return <>
      {change[1]}
      <span className="my-2 flex flex-wrap items-center gap-2 rounded-xl bg-white p-3 tabular-nums">
        <span className="text-sub"><span className="sr-only">변경 전 </span>{change[2]}</span>
        → <strong className="text-warn"><span className="sr-only">변경 제안 </span>{change[3]}</strong>
      </span>
      {change[4].trim()}
    </>
  }
  return parts.map((part, k) => typeof part === 'string' ? <Emphasis key={k} text={part} /> : (
    <a key={k} href={part.href} target="_blank" rel="noopener noreferrer" className="underline underline-offset-4">지도에서 보기</a>
  ))
}

function confirmLabel(card: NonNullable<ChatMessage['card']>, label: string) {
  if (card.action.type === 'user_rejected') return card.travel ? '추천 대신 이 방법 기억하기' : '거절하기'
  if (label === '문의 시연') return '문의 기록 남기기'
  if (card.action.over_budget) return label  // '예산 넘어도 추가': 예산 초과를 알고 고르게
  return card.travel || ['edit_item', 'add_item', 'move_items'].includes(card.action.type) ? '내 일정에 반영' : label
}

const localTime = (at: string | null, tz: string) => at
    ? <time dateTime={at}>{dayLabel(at, tz).split(' · ')[0]} {hhmm(at, tz)}</time>
    : '확인 필요'

function TravelDetails({ details, tz, open }: {
  details: NonNullable<NonNullable<ChatMessage['card']>['travel']>
  tz: string
  open: boolean
}) {
  const { arrive, cost, kept, deadline, destination } = details
  return (
    <div className="mt-3 rounded-xl bg-white p-4 text-sm [&_dd]:text-right [&_dd]:font-semibold [&_dt]:text-sub">
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
        <dt>숙소 도착 예상</dt><dd>{localTime(arrive, tz)}</dd>
        <dt>추가 비용</dt><dd>{cost.toLocaleString('ko-KR')}원</dd>
        <dt>그대로 갈 수 있는 일정</dt><dd>{kept ? kept.join(', ') || '없음' : '확인 필요'}</dd>
        <dt>언제까지 정해야 하나요</dt><dd>{localTime(deadline, tz)}</dd>
      </dl>
      {open && destination && (
        <a className="mt-2 inline-block break-words underline underline-offset-4" target="_blank" rel="noopener noreferrer"
          href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(destination)}`}>
          지도에서 보기 · {destination}
        </a>
      )}
    </div>
  )
}

function HotelCheckinDetails({ details, tz, open, busy }: { details: HotelCheckin; tz: string; open: boolean; busy: boolean }) {
  const [copyStatus, setCopyStatus] = useState('')
  const late = open && details.deadline && details.estimated_arrival &&
    Date.parse(details.estimated_arrival) > Date.parse(details.deadline)
  async function copyInquiry() {
    try {
      await navigator.clipboard.writeText(details.inquiry)
      setCopyStatus('문의 문구를 복사했어요.')
    } catch {
      setCopyStatus('복사하지 못했어요. 위 문의 문구를 직접 복사해 주세요.')
    }
  }

  return (
    <div className={`mt-3 rounded-2xl p-4 ${late ? 'bg-warn-bg' : 'bg-white'}`}>
      {late && <p className="mb-2 font-bold text-warn">체크인 마감 후 도착할 예정이에요. 숙소에 미리 문의해 주세요.</p>}
      <dl className="grid grid-cols-[1fr_auto] gap-x-2 gap-y-1">
        <dt>체크인 마감</dt><dd>{localTime(details.deadline, tz)}</dd>
        <dt>숙소 도착 예상</dt><dd>{localTime(details.estimated_arrival, tz)}</dd>
      </dl>
      {open && (
        <>
          <button type="button" className="link min-h-11 disabled:opacity-45" disabled={busy} onClick={copyInquiry}>
            체크인 문의 문구 복사
          </button>
          <p className="text-sm text-sub" role="status">{copyStatus}</p>
        </>
      )}
    </div>
  )
}

export function UserBubble({ text }: { text: string }) {
  return (
    <div className="mt-7 flex justify-end">
      <p className="max-w-[85%] rounded-[18px] rounded-tr-md bg-chosen-bg px-4 py-3 text-base leading-[1.65] break-keep whitespace-pre-line [overflow-wrap:anywhere]">
        <span className="sr-only">내 말: </span>{text}
      </p>
    </div>
  )
}
