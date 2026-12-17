import { ArrowLeft, ChevronRight, Hash, Mail, MailOpen } from 'lucide-react'
import { Badge, BottomBar, type Page } from '../components/common/ui'

interface Props {
  go: (p: Page) => void
  onGmail: () => void
  onSample: () => void
}

const row = 'mt-3 flex min-h-[92px] w-full items-center gap-3 rounded-3xl p-4 text-left'

/** 루티 인사와 일정 불러오기 사이(#167): 어디서 일정을 읽을지 고른다. 아직 안 되는 것은 준비 중으로 보인다 */
export function ConnectPage({ go, onGmail, onSample }: Props) {
  return (
    <>
      <div className="fade-in">
        <button type="button" className="link flex min-h-11 items-center gap-1" onClick={() => go('chat')}><ArrowLeft size={18} aria-hidden /> 루티로</button>
        <h1>어디서 일정을 불러올까요?</h1>
        <p className="sub">연결하면 예약을 찾고, 바뀌는 일정을 먼저 알려 드려요.</p>

        <button type="button" className={`${row} bg-choice`} onClick={onGmail}>
          <Mail size={28} strokeWidth={1.8} aria-hidden />
          <span className="min-w-0 flex-1">
            <b className="block">Gmail 연결하기</b>
            <small className="text-[13px] font-normal text-sub">항공권 예약과 도착 변경 메일을 읽어요. 지금은 시연 계정만 열 수 있어요.</small>
          </span>
          <ChevronRight size={20} aria-hidden />
        </button>
        <div className={`${row} border border-line`}>
          <Hash size={28} strokeWidth={1.8} className="text-sub" aria-hidden />
          <span className="min-w-0 flex-1">
            <b className="block">슬랙 연결하기</b>
            <small className="text-[13px] text-sub">동행과 나눈 대화에서 약속을 찾아요.</small>
          </span>
          <Badge tone="neutral">준비 중</Badge>
        </div>

        <p className="sub mt-5">메일은 읽기만 해요. 보내거나 지우지 않아요.</p>
        <button type="button" className="link mt-4 flex min-h-11 items-center gap-1.5" onClick={onSample}>
          <MailOpen size={18} aria-hidden /> 연결 없이 예제 메일로 둘러보기
        </button>
      </div>
      <BottomBar page="chat" go={go} />
    </>
  )
}
