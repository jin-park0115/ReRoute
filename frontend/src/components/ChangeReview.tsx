import { AlertMark } from './chat/arrivals'
import { Emphasis } from './chat/Emphasis'
import { plainReason } from '../services/plainText'
import type { ServerTrip } from '../types/records'
import { WaitButton } from './common/ui'

type Props = {
  review: NonNullable<ServerTrip['response_review']>
  busy: boolean
  alert?: boolean // 같은 소식을 루티가 아직 따로 알리지 않았다: 중요한 소식으로 보여 준다
  onAction: (action: 'review' | 'dismiss') => void
}

/** 검토와 승인 버튼을 분리한다. 여기서는 원래 일정과 제안 카드를 바꾸지 않는다. */
export function ChangeReview({ review, busy, alert, onAction }: Props) {
  const { status, entries } = review
  if (status === 'dismissed' || !entries.length) return null
  const firstNote = entries.findIndex(entry => !entry.action)
  const canReview = status === 'available' || status === 'retry'
  const plain = entries.map(e => plainReason(e.reason))
  const arrival = /^\d\d\/\d\d \d\d:\d\d 도착 예정 · /
  const rows = entries.map(({ action }, i) => {
    // 같은 도착 시각이 줄마다 되풀이되면 처음 한 번만 적는다
    const head = arrival.exec(plain[i])?.[0]
    const text = head && plain.findIndex(t => t.startsWith(head)) < i ? plain[i].slice(head.length) : plain[i]
    return <li key={i}>
      {i === firstNote && i > 0 && <p className="mb-2 border-t border-line pt-3 text-sm font-semibold text-sub">함께 알아 두세요</p>}
      {action && <strong className="block">{i + 1}. {action}</strong>}
      <p className={action ? 'sub mt-0' : 'border-l-2 pl-2.5 ' + (alert ? 'border-alert/40' : 'border-primary/35')}><Emphasis text={text} /></p>
    </li>
  })
  return (
    <section className={`${alert ? 'alert' : 'box'} break-keep`} aria-label="바뀐 소식 정리">
      <h3 className="flex items-center gap-2 text-base font-bold">{alert && <AlertMark />}{status === 'ready' ? '이 순서로 확인해 보세요' : '확인할 일이 있어요'}</h3>
      <ol className="mt-3 space-y-3 text-sm">{rows.slice(0, 2)}</ol>
      {rows.length > 2 && <details className="fold"><summary>{rows.length - 2}개 더 보기</summary><ol className="space-y-3 text-sm">{rows.slice(2)}</ol></details>}
      {status === 'retry' && <p role="status" className="sub mt-3 text-warn">정리하지 못했어요. 잠시 뒤 다시 시도해 주세요.</p>}
      {status === 'hold' && <p className="sub mt-3">무엇부터 할지는 정하지 못했어요. 위 내용을 하나씩 확인해 주세요.</p>}
      {status === 'running' && <p role="status" className="sub mt-3">무엇부터 하면 좋을지 살펴보고 있어요.</p>}
      {status === 'ready' && <p className="sub mt-3">일정은 그대로예요. 바꿀 때는 카드마다 직접 승인해 주세요.</p>}
      <div className="mt-4 flex flex-wrap items-center gap-x-4">
        {canReview && <WaitButton className="btn-main" busy={busy}
          onClick={() => onAction('review')}>{status === 'retry' ? '동의하고 다시 검토하기' : '동의하고 대응 순서 보기'}</WaitButton>}
        <WaitButton className="min-h-11 text-sm font-medium text-sub underline underline-offset-4" busy={busy} onClick={() => onAction('dismiss')}>이번 안내 닫기</WaitButton>
      </div>
      {canReview && <details className="fold text-[13px] text-sub">
        <summary>일정 정보를 외부 AI에 보내요</summary>
        <p>바뀐 소식의 종류, 같은 일정인지, 꼭 지킬 일정인지와 할 수 있는 일을 OpenAI 또는 Anthropic에 보내요. 메일과 대화 원문은 보내지 않아요.</p>
      </details>}
    </section>
  )
}
