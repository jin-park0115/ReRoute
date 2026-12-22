import { ChevronRight, Hash, Mail } from 'lucide-react'
import { useState } from 'react'
import { PeriodFields } from '../components/bookings/PeriodFields'
import { BackLink, BottomBar, type Page } from '../components/common/ui'
import { loadPeriod, periodError, savePeriod, type TripPeriod } from '../services/tripPeriod'

interface Props {
  go: (p: Page) => void
  onGmail: () => void
  onSlack: () => void
}

const row = 'flex min-h-[84px] w-full items-center gap-3.5 rounded-3xl bg-choice p-4 text-left'
const mark = 'grid size-11 flex-none place-items-center rounded-full bg-white text-primary'

/** 루티 인사와 일정 불러오기 사이(#167): 어디서 일정을 읽을지 고른다.
 *  메일은 여행 기간을 알아야 그 기간의 예약만 고른다: 온보딩에서 고른 기간을 채워 두고, 새 여행이면 여기서 고친다 */
export function ConnectPage({ go, onGmail, onSlack }: Props) {
  const [period, setPeriod] = useState<TripPeriod>(() => loadPeriod() ?? { start: '', end: '' })
  const ready = periodError(period) === null
  return (
    <>
      <div className="fade-in">
        <BackLink onClick={() => go('chat')}>루티</BackLink>
        <h1 className="mt-1">어디서 일정을<br />불러올까요?</h1>

        <section aria-label="여행 기간" className="mt-6">
          <PeriodFields value={period} onChange={setPeriod} />
        </section>

        <div className="mt-6 space-y-2.5">
          <button type="button" className={`${row} disabled:opacity-55`} disabled={!ready} onClick={() => { savePeriod(period); onGmail() }}>
            <span className={mark}><Mail size={21} aria-hidden /></span>
            <span className="min-w-0 flex-1">
              <b className="block text-base">Gmail 예약 메일</b>
              <span className="text-sm font-normal text-sub">{ready ? '이 기간의 항공·숙소·렌터카 예약을 찾아요.' : '여행 기간을 먼저 골라 주세요.'}</span>
            </span>
            <ChevronRight size={20} className="text-mute" aria-hidden />
          </button>
          <button type="button" className={row} onClick={onSlack}>
            <span className={mark}><Hash size={21} aria-hidden /></span>
            <span className="min-w-0 flex-1">
              <b className="block text-base">Slack 대화</b>
              <span className="text-sm font-normal text-sub">함께 가는 사람들과 정한 약속을 찾아요.</span>
            </span>
            <ChevronRight size={20} className="text-mute" aria-hidden />
          </button>
        </div>
        <p className="sub mt-4">메일과 대화는 읽기만 해요. 직접 고르거나 승인한 것만 일정에 넣어요.</p>
      </div>
      <BottomBar page="chat" go={go} />
    </>
  )
}
