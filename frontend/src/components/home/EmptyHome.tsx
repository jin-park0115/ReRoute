// 아직 일정이 하나도 없는 여행의 홈: 루티가 여행을 등록하자고 권한다
import { CalendarCheck, CloudSun, Route, type LucideIcon } from 'lucide-react'
import { myRoutie, Routie } from '../chat/Routie'
import { BottomBar, type Page } from '../common/ui'

const HELPS: [LucideIcon, string, string][] = [
  [CalendarCheck, '예약을 한눈에', '항공·숙소·렌터카를 날짜 순서로 정리해요.'],
  [CloudSun, '날씨도 미리', '야외 일정에 비나 강풍 예보가 있는지 확인해요.'],
  [Route, '일정이 꼬이면 대안까지', '비행기가 늦어지면 갈 수 있는 방법을 찾아요.'],
]

/** onAdd: 예약 없이 일정을 직접 넣는 화면. 아직 여행이 없어 넣을 곳이 없으면 버튼을 그리지 않는다 */
export function EmptyHome({ page = 'home', go, onCreate, onAdd }: { page?: Page; go: (p: Page) => void; onCreate?: () => void; onAdd?: () => void }) {
  return (
    <>
      <div className="fade-in">
        <div className="flex flex-col items-center pt-2">
          <p className="relative mb-3 rounded-2xl bg-chosen-bg px-4 py-2.5 text-[15px] font-bold text-primary">
            우리, 어디로 떠나요?
            <span className="absolute -bottom-1.5 left-1/2 size-3 -translate-x-1/2 rotate-45 bg-chosen-bg" aria-hidden />
          </p>
          <div className="bg-[radial-gradient(ellipse_closest-side,#dcf6ef,transparent)] px-10 drop-shadow-[0_3px_3px_rgba(0,85,75,0.12)]">
            <Routie size={150} sheet={myRoutie()} />
          </div>
        </div>
        <h1 className="mt-4 text-center">루티와 함께할<br />여행을 등록해 주세요</h1>
        <p className="sub text-center">예약을 불러오거나 직접 넣으면 루티가 일정을 챙겨 드려요.</p>
        <ul className="mt-5 space-y-3">
          {HELPS.map(([Icon, title, text]) => (
            <li key={title} className="flex items-center gap-3.5">
              <span className="grid size-[42px] flex-none place-items-center rounded-[15px] bg-chosen-bg text-primary"><Icon size={20} strokeWidth={1.8} aria-hidden /></span>
              <span className="min-w-0"><b className="block text-[15px] leading-snug">{title}</b><span className="block text-[13px] text-sub">{text}</span></span>
            </li>
          ))}
        </ul>
        {onAdd && <button type="button" className="link mt-1 block w-full text-center text-sub" onClick={onAdd}>예약 없이 직접 추가하기</button>}
      </div>
      <BottomBar page={page} go={go} cta={onCreate && <button type="button" className="primary" onClick={onCreate}>여행 만들기</button>} />
    </>
  )
}
