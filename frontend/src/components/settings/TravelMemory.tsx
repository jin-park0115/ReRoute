import { useEffect, useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { BottomBar, WaitButton, type PageProps } from '../common/ui'
import { RoutieRow } from './RoutieRow'
import { clearChat, clearMemory, finishTrip, followCommon, saveCommon, saveOptions, type OnboardingTrip } from '../../services/api'
import { changedOptions, type Traveler } from '../../services/onboarding'

const group = 'divide-y divide-line'
const row = 'flex min-h-14 items-center justify-between gap-2'
const summary = row + ' cursor-pointer list-none font-semibold [&::-webkit-details-marker]:hidden'
const arrow = <ChevronDown size={18} className="text-sub transition-transform group-open:rotate-180" aria-hidden />
const discard = () => window.confirm('저장하지 않은 변경 사항을 버릴까요?')
const defaults: Traveler = { preferred_transport: 'any', decide_style: 'compare', buffer_min: 0,
  checked_bag: null, allow_flight_change: true, heavy_luggage: false, can_drive: false }

export function TravelMemory({ trip, go, onSaved }: {
  trip: OnboardingTrip; go: PageProps['go']; onSaved: (t: OnboardingTrip) => void
}) {
  const [common, setCommon] = useState(false)
  const [changes, setChanges] = useState<Traveler>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const base = common ? trip.shared ?? {} : { ...defaults, ...trip.traveler }
  const draft = { ...base, ...changes }
  const edits = changedOptions(base, draft)
  const dirty = edits.length > 0
  const cost = draft.max_extra_cost
  const invalid = cost === undefined ? !common : !Number.isSafeInteger(cost) || cost < 0

  useEffect(() => {
    if (!dirty && !busy) return
    function leave(e: Event) {
      if (busy || !discard()) e.preventDefault()
    }
    function unload(e: BeforeUnloadEvent) {
      e.preventDefault()
      e.returnValue = true
    }
    window.addEventListener('settings-leave', leave)
    window.addEventListener('beforeunload', unload)
    return () => {
      window.removeEventListener('settings-leave', leave)
      window.removeEventListener('beforeunload', unload)
    }
  }, [dirty, busy])

  async function run(action: () => Promise<OnboardingTrip>, question?: string) {
    if (busy || (question && !window.confirm(question))) return
    setBusy(true)
    setError('')
    try {
      const result = await action()
      setChanges({})
      onSaved(result)
    } catch (e) {
      setError(e instanceof Error ? e.message : '저장하지 못했어요. 다시 시도해 주세요.')
    } finally { setBusy(false) }
  }
  function switchTab(next: boolean) {
    if (common === next || (dirty && !discard())) return
    setChanges({})
    setError('')
    setCommon(next)
  }
  function reset(key: keyof Traveler, label: string) {
    if (common || !trip.overrides?.includes(key)) return null
    return <button className="mb-1 min-h-11 text-sm text-ink disabled:opacity-40" disabled={dirty}
      aria-label={label + ' 모든 여행 설정으로 되돌리기'}
      onClick={() => run(() => followCommon(key), label + ' 항목을 모든 여행 설정으로 되돌릴까요?')}>모든 여행 설정으로 되돌리기</button>
  }
  function field<K extends keyof Traveler>(key: K, label: string, items: [Traveler[K], string][]) {
    const value = draft[key]
    return <div>
      <label className={row}>
        {label}
        {typeof value === 'boolean' && !common && key !== 'checked_bag' ?
          <input type="checkbox" role="switch" checked={value}
            className="switch"
            onChange={e => setChanges({ ...changes, [key]: e.target.checked })} /> :
          <span className="relative flex items-center text-ink">
            <select className="preference-select peer min-h-11 cursor-pointer appearance-none rounded-xl border-0 bg-transparent pl-3 pr-8 text-right font-medium transition-colors hover:bg-chosen-bg focus-visible:outline-2 focus-visible:outline-primary open:bg-chosen-bg"
              value={String(value)} onChange={e => {
                const item = items.find(([v]) => String(v) === e.target.value)
                setChanges({ ...changes, [key]: item?.[0] })
              }}>
              {common && <option value="undefined">자동</option>}
              {items.map(([v, name]) => <option key={String(v)} value={String(v)}>{name}</option>)}
            </select>
            <ChevronDown className="pointer-events-none absolute right-2 transition-transform peer-open:rotate-180" size={16} aria-hidden />
          </span>}
      </label>
      {reset(key, label)}
    </div>
  }

  return <>
    <h1 className="mb-4">여행 설정</h1>
    <RoutieRow />
    <fieldset disabled={busy} className="min-w-0 space-y-4">
      {!trip.expires_at && <div className="flex rounded-2xl bg-chip p-1">
        {['이번 여행', '모든 여행'].map((text, i) =>
          <button key={text} aria-pressed={common === !!i} onClick={() => switchTab(!!i)}
            className="min-h-11 flex-1 rounded-xl text-sub aria-pressed:bg-white aria-pressed:text-primary aria-pressed:shadow-sm">{text}</button>)}
      </div>}
      <p className="sub mt-0">{common ? '새 여행에 처음 적용되는 취향이에요. 여행마다 따로 정한 값은 그대로예요.' : trip.label}</p>
      {trip.expires_at ? <p>종료한 여행이에요. {new Date(trip.expires_at).toLocaleDateString('ko-KR')}에 삭제돼요.</p> :
        <div key={String(common)} className="space-y-4">
          <section className={group}>
            <div>
              <label className={row}>더 써도 되는 비용
                <span className="flex items-center gap-1 text-ink">
                  <input type="number" inputMode="numeric" min={0} step={1} placeholder={common ? '자동' : '금액'}
                    className="min-h-11 w-28 text-right font-medium tabular-nums placeholder:text-ink [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none"
                    value={cost ?? ''} onChange={e => setChanges({ ...changes,
                      max_extra_cost: e.target.value === '' ? undefined : e.target.valueAsNumber })} /> 원
                </span>
              </label>
              {invalid && <p role="alert" className="pb-2 text-sm text-warn">0원 이상으로 적어 주세요.</p>}
              {reset('max_extra_cost', '더 써도 되는 비용')}
            </div>
            {field('preferred_transport', '선호 이동 수단', [['any', '상관없음'], ['taxi', '택시'], ['limousine', '리무진'], ['public', '대중교통']])}
            {field('decide_style', '추천 방식', [['compare', '직접 비교'], ['pick', '루티 추천']])}
            {field('buffer_min', '일정 사이 여유', [[0, '없음'], [15, '15분'], [30, '30분']])}
          </section>
          <details className={group + ' group'}>
            <summary className={summary}>짐과 이동{arrow}</summary>
            {!common && field('max_transfers', '최대 환승', [0, 1, 2, 3].map(n => [n, n + '회']))}
            {!common && field('can_drive', '운전 가능', [])}
            {field('allow_flight_change', '다른 항공편도 찾기', [[true, '찾기'], [false, '안 찾기']])}
            {field('checked_bag', '위탁 수하물', common ? [[true, '있음'], [false, '없음']] : [[true, '있음'], [false, '없음'], [null, '모름']])}
            {field('heavy_luggage', '무거운 짐', [[true, '있음'], [false, '없음']])}
          </details>
          {!common && <div className={group}>
            <a className={row + ' text-ink'} href="?view=onboarding">여행 취향 다시 고르기<ChevronRight size={18} aria-hidden /></a>
          </div>}
          {common && <div className={group}>
            <WaitButton className={row + ' w-full text-warn disabled:opacity-40'} busy={busy} disabled={dirty || !Object.keys(base).length}
              onClick={() => run(() => saveCommon({}, trip.shared_revision ?? -1),
                '모든 여행 설정을 처음으로 되돌릴까요? 여행마다 따로 정한 값과 대화는 남아요.')}>처음 설정으로 되돌리기</WaitButton>
          </div>}
        </div>}
      {!common && <details className={group + ' group'}>
        <summary className={summary}>여행 관리{arrow}</summary>
        <div className="flex flex-col items-start text-warn [&>button]:min-h-12 [&>button:disabled]:opacity-40">
          {!trip.expires_at && !!trip.traveler.must_keep?.length && <WaitButton busy={busy} disabled={dirty}
            onClick={() => run(() => saveOptions({ must_keep: [] }), '꼭 지키기로 한 일정을 모두 풀까요? 일정은 그대로 남아요.')}>
            꼭 지킬 일정 모두 풀기
          </WaitButton>}
          {!trip.expires_at && !!trip.preferences_log.length && <WaitButton busy={busy} disabled={dirty} onClick={() => run(clearMemory,
            '이 여행에서 추천 대신 고른 방법을 잊을까요? 일정과 설정은 그대로예요.')}>기억한 선택 지우기</WaitButton>}
          <WaitButton busy={busy} disabled={dirty || !trip.chat.length} onClick={() => run(clearChat,
            '이 여행에서 루티와 나눈 대화를 모두 지울까요? 일정과 취향은 남아요.')}>대화 지우기</WaitButton>
          {!trip.expires_at && <WaitButton busy={busy} disabled={dirty} onClick={() => run(finishTrip,
            '이 여행을 종료할까요? 종료하면 고칠 수 없고, 30일 뒤 일정·대화·예약 선택·여행별 기억이 삭제돼요. 모든 여행 설정은 남아요.')}>여행 종료</WaitButton>}
        </div>
      </details>}
      {error && <p role="alert" className="text-warn">{error}</p>}
    </fieldset>
    <BottomBar page="settings" go={go} cta={dirty && <WaitButton className="primary" busy={busy} disabled={invalid}
      onClick={() => run(() => common ? saveCommon(draft, trip.shared_revision ?? -1) : saveOptions(Object.fromEntries(edits)))}>
      {busy ? '저장하고 있어요' : common ? '모든 여행에 저장' : '이번 여행에 저장'}
    </WaitButton>} />
  </>
}
