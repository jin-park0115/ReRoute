import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { Check, ChevronDown, ClipboardList, Hash, MessageCircle, Square, ShieldCheck } from 'lucide-react'
import { getSlackWatch, type SlackStatus, type SlackAction, type SlackNotice, type SlackPlan } from '../../services/api'
import { SlackAccount } from './SlackAccount'
import { createPortal } from 'react-dom'

// 연결 관리는 시트에 두고, 같은 감지 결과의 일정 카드만 대화에 표시한다.
export const SlackNoticeTarget = createContext<{
  target: HTMLElement | null
  onStatus: (status?: SlackStatus) => void
} | null>(null)

function NoticeArticle({ children }: { children: ReactNode }) {
  const target = useContext(SlackNoticeTarget)?.target
  const article = <article className="my-2 rounded-xl bg-slate-50 p-3 text-sm">{children}</article>
  return target ? createPortal(article, target) : article
}

interface Props {
  initial?: SlackStatus
  busy: boolean
  onAction: (action: SlackAction, value?: string, lookback?: string, consent?: boolean) => void
  onConfirm: (id: string, ok: boolean) => void
  onAsked?: () => void  // 루티 채팅에 확인 질문이 새로 올라오면 채팅을 다시 읽는다
}

const button = 'min-h-11 rounded-xl border border-field px-3 text-sm disabled:opacity-50'

function ScheduleReview({ notice, disabled, onConfirm }: {
  notice: SlackNotice; disabled: boolean; onConfirm: Props['onConfirm']
}) {
  if (notice.phase !== 'confirmed') return null
  if (notice.resolution) return (
    <p className="mt-3 flex items-center gap-1 text-sm font-semibold text-primary">
      <Check size={15} aria-hidden />{notice.resolution === 'simulated' ? '업체 문의 모의 기록 · 예약 유지'
        : notice.resolution === 'applied' ? '앱에 반영했어요' : '거절했어요 · 기존 일정 유지'}
    </p>
  )
  if (notice.blocked) return <p className="mt-2 text-sm text-warn">{notice.blocked}</p>
  const { card, change } = notice
  if (!card || change === 'none') return null
  const label = card.type === 'vendor_request' ? '업체 문의 모의 기록'
    : { new: '앱에 추가', changed: '앱 일정 변경', cancelled: '앱에서 약속 취소' }[change]
  return (
    <div className="mt-3 border-t border-field pt-3">
      <p className="flex items-center gap-1 font-semibold text-primary"><ShieldCheck size={16} aria-hidden />반영 전 확인</p>
      <p className="mt-1 break-words leading-relaxed">{card.impact}</p>
      <div className="mt-3 flex gap-2">
        <button type="button" disabled={disabled} className={button} onClick={() => onConfirm(card.card_id, false)}>거절</button>
        <button type="button" disabled={disabled} onClick={() => onConfirm(card.card_id, true)}
          className="min-h-11 flex-1 rounded-xl bg-primary px-2 font-semibold text-white disabled:opacity-50">{label}</button>
      </div>
    </div>
  )
}

const ranges = [
  ['now', '지금부터'], ['24h', '최근 24시간'], ['3d', '최근 3일'], ['7d', '최근 7일'], ['date', '날짜 직접 지정'],
]

function StartWatch({ status, busy, offline, onAction }: Pick<Props, 'busy' | 'onAction'> & {
  status: SlackStatus; offline: boolean
}) {
  const [range, setRange] = useState('now')
  const [date, setDate] = useState('')
  const [consent, setConsent] = useState(false)
  const custom = range === 'date'
  const invalid = (status.live && !consent) || (custom && (!date || date < '1970-01-01' || !!status.today && date > status.today))
  return (
    <form className="mt-3" onSubmit={e => {
      e.preventDefault()
      if (status.ticket && !busy && !offline && !invalid) onAction('start', status.ticket, custom ? date : range, status.live ? consent : undefined)
    }}>
      <p className="break-words text-sm"><b>{!status.live && '#'}{status.channel}</b> ({status.channel_id})
        {!status.live && ' · 실제 Slack은 읽지 않아요.'}</p>
      <fieldset disabled={busy} className="mt-3">
        <legend className="text-sm font-semibold">조회 범위</legend>
        <div className="mt-1 flex flex-wrap gap-1.5">
          {ranges.map(([key, label]) => (
            <label key={key} className="cursor-pointer">
              <input className="peer sr-only" type="radio" name="slack-range" value={key}
                checked={range === key} onChange={() => setRange(key)} />
              <span className={button + ' flex items-center peer-checked:border-primary peer-checked:bg-primary peer-checked:text-white peer-focus-visible:ring-2'}>
                {label}
              </span>
            </label>
          ))}
        </div>
        {custom && <label className="mt-2 block text-sm">
          시작일 · {status.timezone} 기준 00시부터
          <input type="date" className={button + ' mt-1 block w-full min-w-0'} required min="1970-01-01"
            max={status.today} value={date} onChange={e => setDate(e.currentTarget.value)} />
          {date && (date < '1970-01-01' || !!status.today && date > status.today) && <span className="text-warn">1970년부터 여행지의 오늘까지 선택해 주세요.</span>}
        </label>}
      </fieldset>
      <p className="mt-2 text-sm" aria-live="polite">
        {range === 'now' ? '시작 후 새로 온 글과 수정·답글만 처리해요.'
          : '선택한 기간의 대화를 한 번 확인한 뒤 새 글과 수정·답글을 감지해요.'}
      </p>
      {status.live && <div className="mt-3 rounded-xl bg-slate-50 p-3 text-sm">
        <p>동행자에게 먼저 알려 주세요. 루티가 이 방의 일정 이야기를 읽고 짧은 인용을 보여 줘요.</p>
        <p className="sub mt-1">여행 날짜가 없으면 계획과 동행자별 의견을 가명으로 여행에 저장해요. 감지를 중지해도 기획 기록은 남아요.</p>
        <p className="sub mt-1">지금부터를 골라도 수정·답글 확인을 위해 최근 24시간의 글과 스레드를 조회해요.
          Slack에 안내를 자동으로 보내지 않아요. 감지를 중지하면 연결도 해제돼요.</p>
        <label className="mt-2 flex min-h-11 items-center gap-2">
          <input type="checkbox" required checked={consent} disabled={busy}
            onChange={e => setConsent(e.currentTarget.checked)} />
          참여자에게 알리고 동의를 받았어요
        </label>
      </div>}
      <p className="sub">화면을 나가도 계속돼요. 일정은 승인해야 바뀌어요.</p>
      <div className="mt-3 flex gap-2">
        <button type="button" disabled={busy} className={button} onClick={() => onAction('stop')}>취소</button>
        <button type="submit" disabled={busy || offline || invalid}
          className="flex min-h-11 flex-1 items-center justify-center gap-1 rounded-xl bg-primary text-sm text-white disabled:opacity-50">
          <Check size={16} aria-hidden />감지 시작
        </button>
      </div>
    </form>
  )
}

/** 여행 기간(날짜 있는 일정)이 아직 없을 때 Slack 대화에서 나온 계획. 일정은 바꾸지 않고 모아 보여 준다 */
function TripPlans({ plans }: { plans: SlackPlan[] }) {
  return (
    <section className="my-2 rounded-xl bg-slate-50 p-3 text-sm" aria-label="여행 기획 기록">
      <div className="flex items-center gap-1.5">
        <ClipboardList size={15} aria-hidden className="shrink-0 text-primary" />
        <b>여행 기획 기록</b>
        <span className="ml-auto shrink-0 text-xs text-primary">{plans.length}건</span>
      </div>
      <p className="sub mt-1">앱 일정에 없는 계획을 대화에서 나온 대로 모아 둔 거예요. 일정에는 자동으로 추가되지 않아요.</p>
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
  const [open, setOpen] = useState<boolean | null>(null)
  const shouldRefresh = !initial || initial.active || !!open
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
        if (fresh.active) timer = setTimeout(refresh, fresh.live ? 15000 : 4000)
      } catch {
        if (done) return
        setOffline(true)
        timer = setTimeout(refresh, 15000)
      }
    }
    // 화면은 상태만 확인한다. 채팅 화면을 닫아도 서버의 수신 작업은 계속된다.
    if (shouldRefresh) void refresh()
    return () => { done = true; clearTimeout(timer) }
  }, [initial, busy, shouldRefresh])

  const onStatus = useContext(SlackNoticeTarget)?.onStatus
  useEffect(() => { onStatus?.(status) }, [status, onStatus])
  const label = status?.live
    ? status.channel_id ? '그룹 DM · ' + status.channel_id : '그룹 DM'
    : status?.channel ? '#' + status.channel : '채널 연결'
  const pending = status?.phase === 'ready' && status.ticket
  const expanded = !!pending || !!status?.error || (open ?? !!status?.active)
  const state = !status ? '' : ({ replay: '예제 기록', running: '감지 중', ready: '시작 전', stopped: '중지', error: '오류' })[status.phase]
  return (
    <section className="mt-4 rounded-2xl border border-field bg-white px-4 py-1" aria-label="Slack 감지">
      <div className="flex items-center gap-2">
        <button type="button" aria-expanded={expanded} onClick={() => setOpen(!expanded)}
          className="flex min-h-11 min-w-0 flex-1 items-center gap-2 text-sm">
          <Hash size={17} className="shrink-0 text-primary" aria-hidden />
          <b>Slack</b><span className="truncate">{label}</span>
          <span className="ml-auto shrink-0 text-xs text-primary">{state}</span>
          {!pending && !status?.error && <ChevronDown size={16} aria-hidden className={expanded ? 'rotate-180' : ''} />}
        </button>
        {status?.active && <button type="button" disabled={busy} onClick={() => onAction('stop')}
          className="flex min-h-11 items-center gap-1 text-sm text-primary"><Square size={13} aria-hidden />{status.live ? '중지 및 해제' : '중지'}</button>}
      </div>
      <div aria-live="polite" aria-relevant="additions text">
        {status?.notices?.map(n => (
          <NoticeArticle key={n.title + n.summary}>
            <div className="flex items-center gap-1.5">
              <MessageCircle size={15} aria-hidden className="shrink-0 text-primary" />
              <b className="min-w-0 break-words">{status.live && n.change !== 'new' && '앱 일정 · '}{n.title}</b>
              <span className={'ml-auto shrink-0 text-xs font-semibold ' +
                (n.phase === 'confirmed' ? 'text-primary' : 'text-warn')}>{n.label}</span>
            </div>
            <p className="mt-2 font-medium tabular-nums">{n.summary}</p>
            {!n.question && n.phase === 'inferred' && <p className="mt-1">화제가 바뀌었지만 동의는 확인되지 않았어요.</p>}
            {!n.question && n.phase === 'conflict' && <p className="mt-1">의견이 엇갈려 앱 일정은 그대로예요. 대화를 확인해 주세요.</p>}
            <p className="sub mt-2 break-words">{n.evidence}</p>
            {n.question && <div className="mt-3 border-t border-field pt-3">
              <p className="font-semibold text-primary">루티</p>
              <p className="mt-1 break-words leading-relaxed">{n.question}</p>
              {!!n.options?.length && <div className="mt-2 flex flex-wrap gap-2">
                {n.options.map(o => (
                  <button key={o.choice_id} type="button" disabled={busy || offline || !!status.error}
                    className={button + ' tabular-nums'} onClick={() => onAction('answer', o.choice_id)}>{o.label}</button>
                ))}
              </div>}
            </div>}
            <ScheduleReview notice={n} disabled={busy || offline || !!status.error} onConfirm={onConfirm} />
          </NoticeArticle>
        ))}
      </div>
      {!!status?.plans?.length && <TripPlans plans={status.plans} />}
      {offline && <p role="alert" className="sub pb-2">상태 확인이 지연되고 있어요. 잠시 후 다시 확인할게요.</p>}
      {status?.error && <p role="alert" className="pb-2 text-sm text-red-700">{status.error}</p>}
      {expanded && status && (
        <div className="pb-3">
          {status.active && status.tally && status.received > 0 && <p className="sub" role="status">
            {status.tally.found ? `찾은 일정 변경 ${status.tally.found}건` : '찾은 일정 변경은 아직 없어요'}
            {!!status.tally.planned && ` · 여행 기획 기록 ${status.tally.planned}건`}
            {status.tally.skipped > 0 && ` · 여행 기간 밖이라 건너뜀 ${status.tally.skipped}건`}
            {' · '}일정 이야기 아님 {status.tally.ignored}건
            {status.tally.other > 0 && ` · 따르지 않는 지시 등 ${status.tally.other}건`}
          </p>}
          {status.live && <SlackAccount connected={!!status.connected} busy={busy || offline}
            selecting={!pending && !status.active} onAction={onAction} />}
          {pending ? (
            <StartWatch key={pending} status={status} busy={busy} offline={offline} onAction={onAction} />
          ) : status.live ? null : status.active ? (
            <p className="sub">채널을 바꾸려면 먼저 중지해 주세요.</p>
          ) : (
            <form className="mt-2" onSubmit={e => {
              e.preventDefault()
              if (!busy && target.trim()) { onAction('select', target.trim()); setTarget('') }
            }}>
              {!status.live && <div className="mb-2 flex gap-2">
                {['제주여행', '공항픽업'].map(name => <button key={name} type="button" disabled={busy}
                  className={button} onClick={() => onAction('select', name)}>#{name}</button>)}
              </div>}
              <div className="flex gap-2">
                <input className="min-h-11 min-w-0 flex-1 rounded-xl border border-field px-3 text-sm" value={target}
                  maxLength={500} disabled={busy} onChange={e => setTarget(e.currentTarget.value)}
                  aria-label="Slack 채널 이름, 링크 또는 ID" placeholder="예제 채널 이름 또는 ID" />
                <button className={button} disabled={busy || !target.trim()}>확인</button>
              </div>
            </form>
          )}
        </div>
      )}
    </section>
  )
}
