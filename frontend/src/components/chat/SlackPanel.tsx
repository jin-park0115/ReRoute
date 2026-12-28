import { Emphasis } from './Emphasis'
import { plainReply, plainSlackEvidence } from '../../services/plainText'
import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { Check, Hash } from 'lucide-react'
import { getSlackWatch, type SlackStatus, type SlackAction, type SlackNotice, type SlackPlan } from '../../services/api'
import { SlackAccount } from './SlackAccount'
import { createPortal } from 'react-dom'
import { DateField } from '../common/DateField'
import { Meter, WaitButton } from '../common/ui'

// 연결 관리는 시트에 두고, 같은 감지 결과의 일정 카드만 대화에 표시한다.
export const SlackNoticeTarget = createContext<{
  /** 소식의 자리. 루티가 대화에서 이미 물었거나 끝난 일이면 null */
  target: (key: string) => HTMLElement | null
  onStatus: (status?: SlackStatus) => void
} | null>(null)

export const noticeKey = (n: SlackNotice) => n.title + n.summary

function NoticeArticle({ name, children }: { name: string; children: ReactNode }) {
  const context = useContext(SlackNoticeTarget)
  const target = context?.target(name)
  const article = <article className="box text-sm">{children}</article>
  return context ? target ? createPortal(article, target) : null : article
}

/** 루티가 대화에서 물을 때 함께 보여 주는 근거: 지금 일정 → 나온 시각, 누가 뭐라고 했는지 */
export function NoticeFacts({ notice }: { notice: SlackNotice }) {
  return <div className="text-sm">
    <Summary text={notice.summary} />
    <p className="sub break-words">{plainSlackEvidence(notice.evidence)}</p>
    {notice.card && <p className="mt-3 break-words leading-relaxed"><Emphasis text={plainReply(notice.card.impact)} /></p>}
  </div>
}

interface Props {
  initial?: SlackStatus
  busy: boolean
  onAction: (action: SlackAction, value?: string, lookback?: string, consent?: boolean, remember?: boolean) => void
  onConfirm: (id: string, ok: boolean) => void
  onAsked?: () => void  // 루티 채팅에 확인 질문이 새로 올라오면 채팅을 다시 읽는다
}

/** 서버의 'Slack 20:00 / 앱 19:00'은 지금 일정 → 대화에서 나온 시각 순서로 보여 준다 */
function Summary({ text }: { text: string }) {
  const parts = /^Slack (.+) \/ 앱 (.+?)(?: · 앱 기준일 \d{4}-(\d\d)-(\d\d))?$/.exec(text)
  if (!parts) return <p className="mt-1.5 text-base font-bold tabular-nums">{text}</p>
  return <p className="mt-1.5 flex flex-wrap items-baseline gap-x-2 tabular-nums">
    <span className="text-sub"><span className="sr-only">지금 일정 </span>{parts[3] && `${parts[3]}/${parts[4]} `}{parts[2]}</span><span aria-hidden className="text-sub">→</span>
    <b className="text-base"><span className="sr-only">대화에서 나온 시각 </span>{parts[1]}</b>
  </p>
}

/** 서버의 판정 이름을 사용자 말로 */
const LABEL: Record<string, string> = {
  '명시적 합의': '합의했어요', '동의 미확인': '동의 확인 필요', '확인 전 단서': '확인 필요', 제안: '의견 나누는 중',
  '의견 충돌': '의견이 달라요', '사용자가 고름': '내가 골랐어요', '사용자가 시각을 고름': '내가 골랐어요', '그대로 두기로 함': '그대로 두기로 했어요',
}
const plainLabel = (label: string) => { const last = label.split(' · ').at(-1)!; return LABEL[last] ?? last }

/** 승인 버튼은 눌렀을 때 실제로 일어나는 일을 적는다. 업체 예약은 일정을 바꾸지 않고 문의만 기록한다 */
export const approveLabel = ({ card, change }: SlackNotice) => card?.type === 'vendor_request' ? '문의 기록 남기기'
  : { new: '일정에 추가', changed: '일정 바꾸기', cancelled: '일정에서 빼기', none: '확인' }[change]

function ScheduleReview({ notice, disabled, onConfirm }: {
  notice: SlackNotice; disabled: boolean; onConfirm: Props['onConfirm']
}) {
  if (notice.phase !== 'confirmed') return null
  if (notice.resolution) return (
    <p className="mt-3 flex items-center gap-1 text-sm font-semibold text-primary">
      <Check size={15} aria-hidden />{notice.resolution === 'simulated' ? '업체 문의를 기록했어요 · 예약은 그대로예요'
        : notice.resolution === 'applied' ? '내 일정에 반영했어요' : '기존 일정을 그대로 뒀어요'}
    </p>
  )
  if (notice.blocked) return <p className="mt-2 text-sm text-warn">{notice.blocked}</p>
  const { card, change } = notice
  if (!card || change === 'none') return null
  const label = approveLabel(notice)
  return (
    <div className="mt-3">
      <p className="break-words leading-relaxed"><Emphasis text={plainReply(card.impact)} /></p>
      {card.type === 'vendor_request' && <p className="sub">업체에 실제로 연락하지는 않아요.</p>}
      <div className="mt-3 flex gap-2">
        <WaitButton busy={disabled} className="btn" onClick={() => onConfirm(card.card_id, false)}>그대로 두기</WaitButton>
        <WaitButton busy={disabled} onClick={() => onConfirm(card.card_id, true)} className="btn-main flex-1">{label}</WaitButton>
      </div>
    </div>
  )
}

const ranges = [
  ['now', '지금부터'], ['24h', '최근 24시간'], ['3d', '최근 3일'], ['7d', '최근 7일'], ['date', '날짜 고르기'],
]

function StartWatch({ status, busy, offline, onAction }: Pick<Props, 'busy' | 'onAction'> & {
  status: SlackStatus; offline: boolean
}) {
  const [range, setRange] = useState('now')
  const [date, setDate] = useState('')
  const [consent, setConsent] = useState(false)
  const [remember, setRemember] = useState(false)
  const [sent, setSent] = useState(false)
  const custom = range === 'date'
  const invalid = (status.live && !consent) || (custom && (!date || date < '1970-01-01' || !!status.today && date > status.today))
  return (
    <form className="mt-3" onSubmit={e => {
      e.preventDefault()
      if (!status.ticket || busy || offline || invalid) return
      setSent(true)
      onAction('start', status.ticket, custom ? date : range, status.live ? consent : undefined, status.can_remember && remember)
    }}>
      <p className="break-words text-sm">{status.live ? <b>고른 대화방에서 일정 이야기를 찾을게요</b>
        : <><b>#{status.channel}</b> · 체험용 대화예요. 실제 Slack은 읽지 않아요.</>}</p>
      <fieldset disabled={busy} className="mt-4">
        <legend className="text-sm font-semibold">언제 대화부터 볼까요?</legend>
        <div className="mt-2 flex flex-wrap gap-2">
          {ranges.map(([key, label]) => (
            <label key={key} className="cursor-pointer">
              <input className="peer sr-only" type="radio" name="slack-range" value={key}
                checked={range === key} onChange={() => setRange(key)} />
              <span className="flex min-h-11 items-center rounded-full bg-chip px-4 text-sm font-medium peer-checked:bg-primary peer-checked:text-white peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-primary">
                {label}
              </span>
            </label>
          ))}
        </div>
        {custom && <DateField className="mt-3" label="이날 0시부터" title="언제 대화부터 볼까요?" min="1970-01-01"
          max={status.today} value={{ start: date, end: '' }} onChange={p => setDate(p.start)} />}
      </fieldset>
      {status.live && <>
        <p className="mt-4 text-sm">일정 이야기를 짧게 인용해 보여 드리고, 대화 속 여행 계획은 가명으로 저장해요.</p>
        <details className="fold mt-0">
          <summary>읽고 저장하는 내용 자세히</summary>
          <ul className="list-disc space-y-1.5 pl-5 text-sm text-sub">
            <li>수정된 글과 답글을 놓치지 않으려고 최근 24시간 대화도 함께 읽어요.</li>
            <li>여행 날짜가 정해지기 전에 나온 계획과 의견만 저장하고, 그만 봐도 남아 있어요.</li>
            <li>그만 보면 Slack 연결도 함께 끊어져요. Slack에 글을 남기지 않아요.</li>
          </ul>
        </details>
        <label className="mt-1 flex min-h-11 cursor-pointer items-center gap-2.5 text-sm font-medium">
          <input type="checkbox" className="size-5 flex-none accent-[var(--color-primary)]" required checked={consent} disabled={busy}
            onChange={e => setConsent(e.currentTarget.checked)} />
          대화방 사람들에게 알리고 동의를 받았어요
        </label>
        {status.can_remember && <label className="mt-2 flex cursor-pointer items-start gap-2.5 text-sm">
          <input type="checkbox" className="mt-0.5 size-5 flex-none accent-[var(--color-primary)]"
            checked={remember} disabled={busy} onChange={e => setRemember(e.currentTarget.checked)} />
          <span><b>이 여행에서 7일간 연결 유지 (선택)</b>
            <span className="sub mt-1 block">서버가 재시작돼도 이 여행을 열면 이어서 읽어요. 연결 토큰과 계정·대화방 식별값, 조회 범위와 읽은 위치, 대화 연결과 거절한 제안을 구분하는 메시지 식별값을 암호화해 저장해요. 대화 원문은 저장하지 않아요. 그만 보거나 여행을 종료하면 지워요.</span>
          </span>
        </label>}
      </>}
      <div className="mt-3 flex gap-2">
        <WaitButton busy={busy} className="btn" onClick={() => onAction('stop')}>취소</WaitButton>
        <WaitButton type="submit" busy={busy} disabled={offline || invalid} className="btn-main flex-1">{busy && sent ? '시작하고 있어요' : '확인 시작'}</WaitButton>
      </div>
      <p className="sub mt-2 text-center">일정은 내가 승인해야 바뀌어요.</p>
    </form>
  )
}

/** 여행 기간(날짜 있는 일정)이 아직 없을 때 Slack 대화에서 나온 계획. 일정은 바꾸지 않고 모아 보여 준다 */
function TripPlans({ plans }: { plans: SlackPlan[] }) {
  return (
    <section className="box text-sm" aria-label="대화에서 나온 계획">
      <div className="flex items-baseline justify-between gap-2">
        <b>대화에서 나온 계획</b>
        <span className="shrink-0 text-sub">{plans.length}개</span>
      </div>
      <p className="sub">아직 일정에는 넣지 않았어요.</p>
      <ul className="mt-2 space-y-2">
        {plans.slice(-20).map(p => (
          <li key={p.at + p.summary} className="border-t border-field pt-2 first:border-0 first:pt-0">
            <p className="font-medium tabular-nums break-words">{p.summary}</p>
            <p className="sub mt-0.5 break-words">
              {p.who ?? '누군가'} 제안
              {p.agreed.length > 0 && ` · ${p.agreed.join(', ')} 동의`}
              {p.objected.length > 0 && ` · ${p.objected.join(', ')} 반대`}
            </p>
          </li>
        ))}
      </ul>
    </section>
  )
}

export function SlackPanel({ initial, busy, onAction, onConfirm, onAsked }: Props) {
  const [target, setTarget] = useState('')
  const [status, setStatus] = useState(initial)
  const [offline, setOffline] = useState(false)

  useEffect(() => {
    let done = false
    let timer: ReturnType<typeof setTimeout>
    if (busy) return
    setStatus(initial)
    setOffline(false)
    let asked = initial?.asked ?? 0  // 채팅을 읽은 때 이미 올라와 있던 질문 수
    async function refresh() {
      try {
        const fresh = await getSlackWatch()
        if (done) return
        if ((fresh.asked ?? 0) > asked) onAsked?.()
        asked = fresh.asked ?? 0
        setStatus(fresh)
        setOffline(false)
        if (fresh.active || fresh.recovery_error) timer = setTimeout(refresh, fresh.reading ? 2000 : fresh.live ? 15000 : 4000)
      } catch {
        if (done) return
        setOffline(true)
        timer = setTimeout(refresh, 15000)
      }
    }
    // 화면은 상태만 확인한다. 채팅 화면을 닫아도 서버의 수신 작업은 계속된다.
    void refresh()
    return () => { done = true; clearTimeout(timer) }
  }, [initial, busy])

  const onStatus = useContext(SlackNoticeTarget)?.onStatus
  useEffect(() => { onStatus?.(status) }, [status, onStatus])
  const pending = status?.phase === 'ready' && status.ticket
  const state = !status ? '' : ({ replay: '체험용 대화를 보고 있어요', running: status.reading ? '지난 대화를 확인하고 있어요' : '대화를 확인하고 있어요', ready: '', stopped: '', error: '확인이 멈췄어요' })[status.phase]
  return (
    <div>
      {status?.active && (
        <div className="mt-3 flex items-center justify-between gap-3 rounded-2xl bg-surface py-2 pr-2 pl-4">
          <div className="min-w-0 flex-1 text-sm" role="status">
            <b className={status.phase === 'error' ? 'text-warn' : 'text-primary'}>{state}</b>
            {status.phase === 'running' && status.reading && <>
              <p className="text-sub tabular-nums">조금만 기다려 주세요{status.reading.total > 0 && ` · ${status.reading.total}개 중 ${status.reading.done}개`}</p>
              {status.reading.total > 0 && <Meter {...status.reading} />}
            </>}
            {!status.reading && status.tally && status.received > 0 && <p className="text-sub">
              {status.notices?.length ? `바뀐 일정 ${status.notices.length}건을 찾았어요` : '아직 정해진 변경은 없어요'}
              {!!status.tally.planned && ` · 계획 ${status.tally.planned}개`}
              {status.tally.skipped > 0 && ` · 여행 기간 밖 ${status.tally.skipped}건`}
            </p>}
          </div>
          <WaitButton busy={busy} className="btn shrink-0 bg-white" onClick={() => onAction('stop')}>그만 보기</WaitButton>
        </div>
      )}
      <div aria-live="polite" aria-relevant="additions text">
        {status?.notices?.map(n => (
          <NoticeArticle key={noticeKey(n)} name={noticeKey(n)}>
            <p className="flex items-center gap-1.5 text-[13px] text-sub">
              <Hash size={14} aria-hidden className="shrink-0" />Slack 대화에서
              <span className={'badge ml-auto ' + (n.phase === 'confirmed' ? 'ok' : '')}>{plainLabel(n.label)}</span>
            </p>
            <b className="mt-2 block break-words text-base leading-relaxed">{n.resolution ? (n.question || n.title).replace(/ [^.?!]*까요\?$/, '') : n.question || n.title}</b>
            {!n.resolution && <Summary text={n.summary} />}
            {!n.question && n.phase === 'inferred' && <p className="mt-1">반대는 없었지만 동의했는지는 분명하지 않아요.</p>}
            {!n.question && n.phase === 'conflict' && <p className="mt-1">의견이 엇갈려 일정은 그대로 뒀어요. 대화를 확인해 주세요.</p>}
            <p className="sub break-words">{plainSlackEvidence(n.evidence)}</p>
            {!!n.options?.length && <div className="mt-3 flex flex-wrap gap-2">
              {n.options.map(o => (
                <WaitButton key={o.choice_id} busy={busy} disabled={offline || !!status.error}
                  className="btn-main tabular-nums" onClick={() => onAction('answer', o.choice_id)}>{o.label}</WaitButton>
              ))}
            </div>}
            <ScheduleReview notice={n} disabled={busy || offline || !!status.error} onConfirm={onConfirm} />
          </NoticeArticle>
        ))}
      </div>
      {!!status?.plans?.length && <TripPlans plans={status.plans} />}
      {offline && <p role="alert" className="sub pb-2">연결이 느려요. 잠시 뒤 다시 확인할게요.</p>}
      {status?.remembered && status.active && <p className="sub mt-2">이 여행에서 연결 유지 중 · 시작일부터 최대 7일</p>}
      {status?.checkpoint_failed && <p role="alert" className="mt-2 text-sm text-warn">
        {status.remembered ? '읽은 위치를 저장하지 못했어요.' : '감지 중이지만 연결 유지 정보가 저장됐는지 확인하지 못했어요.'} 다음 확인 때 다시 저장할게요.
      </p>}
      {status?.error && <p role="alert" className="mt-2 text-sm text-warn">{status.error}</p>}
      {status && <>
          {(status.recovery_error || (status.remembered && !status.connected)) ?
            <WaitButton className="btn mt-2" busy={busy} onClick={() => onAction('disconnect')}>저장된 연결 지우기</WaitButton>
            : status.live && <SlackAccount connected={!!status.connected} busy={busy || offline}
              selecting={!pending && !status.active} onAction={onAction} />}
          {pending ? (
            <StartWatch key={pending} status={status} busy={busy} offline={offline} onAction={onAction} />
          ) : status.live || status.active ? null : (
            <form className="mt-3" onSubmit={e => {
              e.preventDefault()
              if (!busy && target.trim()) { onAction('select', target.trim()); setTarget('') }
            }}>
              <p className="sub mb-2">체험용 대화방을 골라 볼 수 있어요. 실제 Slack은 읽지 않아요.</p>
              <div className="mb-2 flex gap-2">
                {['제주여행', '공항픽업'].map(name => <WaitButton key={name} busy={busy}
                  className="btn" onClick={() => onAction('select', name)}>#{name}</WaitButton>)}
              </div>
              <div className="flex gap-2">
                <input className="field min-h-11 flex-1" value={target}
                  maxLength={500} disabled={busy} onChange={e => setTarget(e.currentTarget.value)}
                  aria-label="Slack 대화방 이름" placeholder="대화방 이름" />
                <WaitButton className="btn" type="submit" busy={busy} disabled={!target.trim()}>확인</WaitButton>
              </div>
            </form>
          )}
      </>}
    </div>
  )
}
