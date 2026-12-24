import { ArrowLeft, ArrowLeftRight, Backpack, Bus, CarTaxiFront, Check, Coffee, Luggage, PiggyBank, Plane, Scale, Shuffle, Sparkles, Timer, TrainFront, Zap, type LucideIcon } from 'lucide-react'
import { useEffect, useState } from 'react'
import { PeriodFields } from '../components/bookings/PeriodFields'
import { chooseRoutie, myRoutie, Routie, ROUTIE_NAMES, type RoutieSheet } from '../components/chat/Routie'
import type { Replay } from '../hooks/useReplay'
import { personal } from '../services/session'
import { finishOnboarding, setOption, type OnboardingTrip } from '../services/api'
import { GROUP_TITLES, INTERESTS, personality, pickedOptions, SCREENS, toggleCard, type OptionName, type Traveler } from '../services/onboarding'
import { clearPeriod, periodError, savePeriod, type TripPeriod } from '../services/tripPeriod'
import type { PlaceCategory } from '../types/records'
import { PLACE_ICON } from './AddItemPage'
import { WaitButton } from '../components/common/ui'

const ICON: Record<string, LucideIcon> = {
  fast: Zap, save: PiggyBank, relaxed: Coffee, tight: Timer, pick: Sparkles, compare: Scale, flex: ArrowLeftRight, fixed: Plane,
  heavy: Luggage, light: Backpack, taxi: CarTaxiFront, limousine: Bus, public: TrainFront, any: Shuffle,
}

interface Props {
  r: Pick<Replay, 'openChat'>
  base: Traveler // 고르기 전 설정
  planned?: TripPeriod | null // 이 여행의 예약을 고를 때 이미 정한 기간. 지난 여행의 기간은 넘기지 않는다
  onBack?: () => void // 첫 화면에서 나가기. 돌아갈 여행이 없으면 버튼을 그리지 않는다
  onDone: (saved: OnboardingTrip | null) => void // 저장한 여행. 저장하지 않고 시작하면 null
}

const STEPS = SCREENS.length + 1 // 취향 카드 화면들 + 관심사

function TasteTile({ on, icon: Icon, label, hint, onClick }: { on: boolean; icon: LucideIcon; label: string; hint: string; onClick: () => void }) {
  return (
    <button type="button" aria-pressed={on} onClick={onClick}
      className={`relative flex min-h-[124px] flex-col items-start rounded-3xl p-4 text-left transition-colors duration-200 ${on ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-choice text-ink'}`}>
      <Icon size={28} strokeWidth={1.8} aria-hidden />
      {on && <Check size={20} strokeWidth={3} className="absolute top-4 right-4" aria-hidden />}
      <b className="pt-3 text-base break-keep">{label}</b>
      <small className="mt-0.5 text-[13px] font-normal break-keep text-sub">{hint}</small>
    </button>
  )
}

/** 관심사 카드. 화면을 꽉 채우고, 여러 개 고를 수 있고 다시 누르면 풀린다 */
export function InterestCards({ picked, onChange }: { picked: PlaceCategory[]; onChange: (next: PlaceCategory[]) => void }) {
  return (
    <div role="group" aria-label="관심사" className="mt-5 mb-4 grid flex-1 auto-rows-fr grid-cols-2 gap-3">
      {INTERESTS.map(({ id, label, hint }) => {
        const on = picked.includes(id)
        return (
          <TasteTile key={id} on={on} icon={PLACE_ICON[id]} label={label} hint={hint}
            onClick={() => onChange(on ? picked.filter((x) => x !== id) : [...picked, id])} />
        )
      })}
    </div>
  )
}

/** 새 여행마다(#167): 취향 2화면 → 관심사 → 성향 카드 → 루티 고르기 → 여행 기간. 마지막에 루티를 만나러 갈 때 한 번에 저장한다.
 *  여행 기간은 메일에서 예약을 고를 때 쓴다(그 기간의 예약만 '확실') */
export function OnboardingPage({ r, base, planned, onBack, onDone }: Props) {
  const [step, setStep] = useState(0)
  const [picked, setPicked] = useState<string[]>([])
  const [interests, setInterests] = useState<PlaceCategory[]>([])
  useEffect(() => { window.scrollTo(0, 0) }, []) // 대화를 내려 보다 처음부터 다시 시작해도 첫 줄부터 보인다
  const [state, setState] = useState<'idle' | 'saving' | 'failed'>('idle')
  const [sheet, setSheet] = useState<RoutieSheet>(myRoutie)
  const [period, setPeriod] = useState<TripPeriod>(planned ?? { start: '', end: '' })
  const screen = SCREENS[step] as (typeof SCREENS)[number] | undefined
  const move = (n: number) => {
    setState('idle')
    setStep(n)
    window.scrollTo(0, 0)
  }

  async function save(withPeriod: boolean) {
    setState('saving')
    if (withPeriod) savePeriod(period)
    else clearPeriod()
    try {
      await r.openChat()
      const options = pickedOptions(picked, interests)
      if (!personal) for (const [name, value] of Object.entries(options)) await setOption(name as OptionName, value)
      const saved = await finishOnboarding(personal ? options : undefined, withPeriod ? period : undefined)
      chooseRoutie(sheet)
      onDone(saved)
    } catch {
      setState('failed')
    }
  }

  const back = (step > 0 || onBack) && (
    <button type="button" aria-label={step ? '이전' : '보던 여행으로 돌아가기'} className="-ml-2.5 grid size-11 place-items-center" disabled={state === 'saving'} onClick={() => step ? move(step - 1) : onBack?.()}>
      <ArrowLeft size={22} aria-hidden />
    </button>
  )
  const foot = 'sticky bottom-0 mt-auto bg-white pt-3 pb-[calc(20px+env(safe-area-inset-bottom))]'

  if (step > STEPS + 1) {
    const ready = periodError(period) === null
    return (
      <div key="period" className="fade-in flex min-h-dvh flex-col pt-3">
        <div className="h-11">{back}</div>
        <h1>언제 여행을 떠나요?</h1>
        <p className="sub">Gmail을 연결하면 이 기간의 예약을 찾아 드려요. 나중에 바꿀 수 있어요.</p>
        <div className="mt-6 mb-4"><PeriodFields value={period} onChange={setPeriod} /></div>
        <div className={foot}>
          {state === 'failed' && (
            <div role="alert" className="mb-3 text-center text-sm">
              <p className="text-warn">고른 취향을 저장하지 못했어요. 다시 눌러 주세요.</p>
              <button type="button" className="link" onClick={() => { chooseRoutie(sheet); onDone(null) }}>저장하지 않고 시작하기</button>
            </div>
          )}
          <WaitButton className="primary" busy={state === 'saving'} disabled={!ready} onClick={() => save(true)}>
            {state === 'saving' ? '저장하고 있어요' : ready ? '루티 만나러 가기' : '여행 기간을 골라 주세요'}
          </WaitButton>
          <WaitButton className="link mt-1 min-h-11 w-full text-center" busy={state === 'saving'} onClick={() => save(false)}>아직 안 정했어요</WaitButton>
        </div>
      </div>
    )
  }

  if (step > STEPS) {
    return (
      <div key="routie" className="fade-in flex min-h-dvh flex-col pt-3">
        <div className="h-11">{back}</div>
        <h1>함께할 루티를 골라 주세요</h1>
        <p className="sub">여행 내내 일정을 챙겨 줄 친구예요.</p>
        <div role="radiogroup" aria-label="루티 캐릭터" className="mt-5 mb-4 grid grid-cols-2 gap-3">
          {(Object.keys(ROUTIE_NAMES) as RoutieSheet[]).map((id) => {
            const on = id === sheet
            return (
              <button key={id} type="button" role="radio" aria-label={ROUTIE_NAMES[id]} aria-checked={on} disabled={state === 'saving'} onClick={() => setSheet(id)}
                className={`relative flex flex-col items-center rounded-3xl px-4 py-8 transition-colors duration-200 ${on ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-choice text-ink'}`}>
                <Routie sheet={id} size={112} burst="jumping" burstKey={on ? 1 : 0} still={!on} />
                {on && <Check size={20} strokeWidth={3} className="absolute top-4 right-4" aria-hidden />}
              </button>
            )
          })}
        </div>
        <div className={foot}>
          <button type="button" className="primary" onClick={() => move(step + 1)}>다음 · 여행 기간 고르기</button>
        </div>
      </div>
    )
  }

  if (step === STEPS) {
    const type = personality({ ...base, ...pickedOptions(picked) })
    const guessed = SCREENS[0].cards.some((c) => !SCREENS[0].cards.some((x) => x.group === c.group && picked.includes(x.id)))
    return (
      <div className="fade-in flex min-h-dvh flex-col pt-3">
        <div className="h-11">{back}</div>
        <section aria-label="여행 성향" className="my-auto py-8 text-center">
          <p className="sub">당신의 여행 성향은</p>
          <h1 className="mt-2 text-[32px]">{type.name}</h1>
          <div className="mt-5 flex flex-wrap justify-center gap-2">
            {type.axes.map((a) => <span key={a} className="rounded-full bg-chosen-bg px-4 py-2 text-sm font-semibold text-chosen">{a}</span>)}
          </div>
          <p className="mx-auto mt-6 max-w-[300px] break-keep">{type.line}</p>
          {guessed && <p className="sub mt-4">고르지 않은 항목은 가장 무난하게 봤어요. 설정에서 언제든 바꿀 수 있어요.</p>}
        </section>
        <div className={foot}>
          <button type="button" className="primary" onClick={() => move(step + 1)}>함께할 루티 고르기</button>
          <button type="button" className="link mt-1 min-h-11 w-full text-center" onClick={() => move(0)}>다시 고르기</button>
        </div>
      </div>
    )
  }

  const mine = screen ? screen.cards.filter((c) => picked.includes(c.id)).map((c) => c.id) : interests
  return (
    <div key={step} className="fade-in flex min-h-dvh flex-col pt-3">
      <div className="flex h-11 items-center justify-between">
        <span className="flex items-center">{back}<small className="text-sub">{step + 1}/{STEPS}</small>
          {personal && step === 0 && <a className="link ml-4 inline-flex min-h-11 items-center" href="?account">내 계정</a>}
        </span>
        <button type="button" className="link min-h-11" onClick={() => {
          if (screen) setPicked(picked.filter((x) => !screen.cards.some((c) => c.id === x)))
          else setInterests([])
          move(step + 1)
        }}>건너뛰기</button>
      </div>
      <h1>{screen?.title ?? '뭐 할 때 제일 즐거워요?'}</h1>
      <p className="sub">이번 여행에 쓸 취향이에요. 마음에 드는 걸 모두 골라 주세요</p>
      {screen ? <div className="mt-2 mb-4">
        {[...new Set(screen.cards.map((c) => c.group))].map((group) => (
          <section key={group} role="group" aria-labelledby={`taste-${group}`} className="mt-7">
            <h2 id={`taste-${group}`} className="mt-0 mb-2.5 text-base">{GROUP_TITLES[group]}</h2>
            <div className="grid grid-cols-2 gap-3">
              {screen.cards.filter((c) => c.group === group).map((c) => {
                return (
                  <TasteTile key={c.id} on={picked.includes(c.id)} icon={ICON[c.id]} label={c.label} hint={c.hint}
                    onClick={() => setPicked(toggleCard(picked, c.id))} />
                )
              })}
            </div>
          </section>
        ))}
      </div> : <InterestCards picked={interests} onChange={setInterests} />}
      <div className={foot}>
        <button type="button" className="primary" disabled={!mine.length} onClick={() => move(step + 1)}>
          {mine.length ? `${mine.length}개 골랐어요 · 다음` : '하나 이상 골라 주세요'}
        </button>
      </div>
    </div>
  )
}
