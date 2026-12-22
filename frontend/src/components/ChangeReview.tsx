import type { ServerTrip } from '../types/records'

type Props = {
  review: NonNullable<ServerTrip['response_review']>
  busy: boolean
  onAction: (action: 'review' | 'dismiss') => void
}

/** 검토와 승인 버튼을 분리한다. 여기서는 원래 일정과 제안 카드를 바꾸지 않는다. */
export function ChangeReview({ review, busy, onAction }: Props) {
  const { status, entries } = review
  if (status === 'dismissed' || !entries.length) return null
  const firstNote = entries.findIndex(entry => !entry.action)
  const canReview = status === 'available' || status === 'retry'
  return (
    <section className="box mt-4 space-y-3 break-keep" aria-label="변경 소식 함께 검토">
      <h3 className="text-base font-bold">{status === 'ready' ? '루티가 제안하는 확인 순서' : '확인이 필요한 변경 소식'}</h3>
      <ol className="space-y-2.5 text-sm">
        {entries.map(({ reason, action }, i) => (
          <li key={i}>
            {i === firstNote && i > 0 && <p className="mb-2 border-t border-field pt-3 font-bold">함께 확인할 내용</p>}
            {action && <strong className="block text-primary">{i + 1}. {action}</strong>}
            <p className={action ? 'sub' : 'border-l-2 border-primary/35 pl-2'}>{reason}</p>
          </li>
        ))}
      </ol>
      {status === 'retry' && <p role="status">검토를 마치지 못했어요. 잠시 후 다시 시도해 주세요.</p>}
      {canReview && <p className="sub">이번 검토에만 변경 종류, 같은 일정인지 여부, 필수 여부와 가능한 조치를 외부 AI(OpenAI 또는 Anthropic)에 보내요. 메일과 대화 원문은 보내지 않아요.</p>}
      {status === 'hold' && <p className="sub">대응 순서를 정하지 못했어요. 위 내용을 직접 확인해 주세요.</p>}
      {status === 'running' && <p role="status">변경 소식을 함께 검토하고 있어요.</p>}
      {status === 'ready' && <p className="sub">일정은 그대로예요. 변경할 때는 각 카드에서 최신 내용을 확인하고 승인해 주세요.</p>}
      <div className="flex flex-wrap items-center gap-x-3">
        {canReview && <button type="button" className="min-h-11 rounded-xl bg-primary px-4 text-sm font-bold text-white" disabled={busy}
          onClick={() => onAction('review')}>{status === 'retry' ? '동의하고 다시 검토하기' : '동의하고 대응 순서 보기'}</button>}
        <button type="button" className="min-h-11 text-sm text-sub underline underline-offset-4" disabled={busy} onClick={() => onAction('dismiss')}>이번 안내 닫기</button>
      </div>
    </section>
  )
}
