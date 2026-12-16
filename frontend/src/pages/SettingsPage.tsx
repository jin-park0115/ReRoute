import { ArrowLeft } from 'lucide-react'
import { useState } from 'react'
import { BottomBar, type PageProps } from '../components/common/ui'
import { Choice, Field, Toggle } from '../components/settings/controls'
import { altArrival, altCost, altName, deriveView, optionVariants, ro, sameOptions, won, type Trip } from '../services/tripView'
import { clearMemory, saveOptions } from '../services/api'
import { personal } from '../services/session'
import type { Run, UserOptions } from '../types/records'

const TRANSPORT = [
  { value: 'any', label: '상관없음' }, { value: 'taxi', label: '택시' },
  { value: 'limousine', label: '리무진' }, { value: 'public', label: '대중교통' },
] as const
const BAG = [{ value: true, label: '있음' }, { value: false, label: '없음' }, { value: null, label: '모름' }]
const NOTIFY = [
  { value: 'app', label: '앱 알림' },
  { value: 'email', label: '메일', disabled: true, note: '준비 중' },
  { value: 'sms', label: '문자', disabled: true, note: '준비 중' },
] as const
const BUDGET_CHIPS = [10000, 30000, 50000]

/** 그 기록의 첫 소식 처리 직후 추천과 제외된 대안. 값은 기록 그대로 */
function outcome(run: Run, trip: Trip) {
  const v = deriveView(run, 1, trip)
  const alts = v.offer?.alternatives ?? []
  return { tz: v.tz, rec: alts.find((a) => a.id === v.offer?.recommended), excluded: alts.filter((a) => !a.pass) }
}

/** #109 기록 비교와 #162 사용자별 여행 설정 */
export function SettingsPage({ r, trip, go, toast }: PageProps & { toast: (t: string) => void }) {
  const v = r.view!
  const current = r.run?.entry.options
  const [edits, setDraft] = useState<UserOptions>()
  const [saving, setSaving] = useState(false)
  const [askClear, setAskClear] = useState(false)
  const [error, setError] = useState('')
  const draft = edits ?? current
  if (!current || !draft) {
    return (
      <>
        <h1>여행 설정</h1>
        <p className="sub">이 장면에는 설정 정보가 없어요.</p>
        <BottomBar page="settings" go={go} />
      </>
    )
  }
  const set = <K extends keyof UserOptions>(k: K, val: UserOptions[K]) => setDraft({ ...draft, [k]: val })
  const changed = !sameOptions(current, draft)
  const match = changed ? optionVariants(r.runs, r.runId).find((x) => sameOptions(x.entry.options!, draft)) : undefined
  const before = r.run && outcome(r.run, trip)
  const after = match && outcome(match, trip)
  const recName = (o?: ReturnType<typeof outcome>) => (o?.rec ? altName(trip, o.rec) : '추천 없음')

  const persist = async (clear: boolean) => {
    setSaving(true)
    setError('')
    try {
      const saved = clear ? await clearMemory() : await saveOptions(draft)
      r.sync(saved)
      if (!clear) setDraft(undefined)
      setAskClear(false)
      toast(clear ? '이번 여행의 선호 기억을 지웠어요.' : '이 여행에 설정을 저장했어요.')
    } catch {
      setError('저장 결과를 확인할 수 없어요. 여행을 다시 열어 확인해 주세요.')
    } finally {
      setSaving(false)
    }
  }

  const apply = () => {
    if (personal) return persist(false)
    if (!match) return
    r.select(match.entry.id, 1)
    toast(after?.rec ? `설정을 바꿨어요 · 추천: ${recName(after)}` : '설정을 바꿨어요')
  }

  return (
    <>
      <button type="button" className="link flex items-center gap-1" onClick={() => go('home')}>
        <ArrowLeft size={18} aria-hidden /> 오늘로
      </button>
      <h1>여행 설정</h1>
      {personal ? (
        <section className="box">
          <h2>이번 여행의 선호 기억</h2>
          {!r.personalTrip ? <p className="sub">여행을 연결한 후에 저장할 수 있어요.</p> : <>
            <p className="sub">거절 기록 {r.personalTrip.preferences_log.length}건 · 같은 이유로 두 번 거절하면 선택한 대안을 먼저 추천해요.</p>
            {askClear ? <>
              <p className="mt-3 text-sm">거절 기록만 지울까요? 예산과 환승 설정, 승인한 일정은 유지돼요.</p>
              <button className="link mr-5" disabled={saving} onClick={() => persist(true)}>기억 지우기</button>
              <button className="link" disabled={saving} onClick={() => setAskClear(false)}>취소</button>
            </> : !!r.personalTrip.preferences_log.length &&
              <button className="link mt-2" disabled={saving} onClick={() => setAskClear(true)}>선호 기억 삭제</button>}
          </>}
          {error && <p role="alert" className="text-warn">{error}</p>}
        </section>
      ) : <p className="sub">바꾸기 전에 추천이 어떻게 달라지는지 먼저 보여 드려요.</p>}

      <section className="box">
        <Field label="추가 비용 상한" hint="일정이 바뀔 때 이동에 더 써도 되는 금액이에요.">
          <div className="flex items-center gap-2">
            <input type="number" inputMode="numeric" min={0} step={1000} aria-label="추가 비용 상한(원)"
              value={draft.max_extra_cost}
              onChange={(e) => set('max_extra_cost', Math.max(0, Math.floor(Number(e.target.value) || 0)))}
              className="min-h-11 w-36 rounded-xl border border-field bg-white px-3 text-right tabular-nums" />
            <span className="text-sm">원</span>
          </div>
          <div className="mt-2 flex gap-2">
            {BUDGET_CHIPS.map((n) => (
              <button key={n} type="button" onClick={() => set('max_extra_cost', n)}
                className="min-h-9 rounded-full bg-chip px-3 text-[13px] font-semibold">{won(n)}</button>
            ))}
          </div>
        </Field>
        <Field label="최대 환승">
          <Choice name="최대 환승" value={draft.max_transfers} onChange={(n) => set('max_transfers', n)}
            items={[0, 1, 2, 3].map((n) => ({ value: n, label: `${n}회` }))} />
        </Field>
        <Field label="위탁 수하물">
          <Choice name="위탁 수하물" value={draft.checked_bag} onChange={(b) => set('checked_bag', b)} items={BAG} />
        </Field>
        <Field label="선호 이동 수단" hint="조건을 넘는 대안 중에서 먼저 추천해요.">
          <Choice name="선호 이동 수단" value={draft.preferred_transport} items={[...TRANSPORT]}
            onChange={(t) => set('preferred_transport', t)} />
        </Field>
        <Field label="짐·항공편">
          <Toggle label="짐이 무거워요 (대중교통 제외)" checked={draft.heavy_luggage} onChange={(b) => set('heavy_luggage', b)} />
          <Toggle label="대체 항공편도 찾아 주세요" checked={draft.allow_flight_change}
            onChange={(b) => set('allow_flight_change', b)} />
        </Field>
        <Field label="꼭 지킬 일정">
          {v.items.filter((i) => i.type !== 'flight').map((i) => (
            <label key={i.id} className="flex min-h-11 items-center gap-2.5 text-[15px]">
              <input type="checkbox" className="size-5 accent-[var(--color-primary)]" checked={draft.must_keep.includes(i.id)}
                onChange={(e) => set('must_keep', e.target.checked
                  ? [...draft.must_keep, i.id] : draft.must_keep.filter((x) => x !== i.id))} />
              {i.name ?? i.id}
            </label>
          ))}
        </Field>
        <Field label="알림 방식">
          <Choice name="알림 방식" value={draft.notify_by} items={[...NOTIFY]} onChange={(n) => set('notify_by', n)} />
        </Field>
      </section>

      {changed && !personal && (
        <section aria-live="polite">
          <h2>이렇게 바뀌어요</h2>
          {after ? (
            <div className="box mt-0">
              <p className="text-[15px]">
                {recName(before) === recName(after)
                  ? <>추천은 <b>{recName(after)}</b> 그대로예요.</>
                  : <><b>{recName(before)}</b> 대신 <b>{ro(recName(after))}</b> 추천해요.</>}
              </p>
              {after.rec && <p className="sub tabular-nums">{altCost(after.rec)} · {altArrival(after.rec, after.tz)}</p>}
              {after.excluded.map((a) => (
                <small key={a.id} className="mt-1.5 block text-xs text-sub">{altName(trip, a)} 제외: {a.reason}</small>
              ))}
            </div>
          ) : (
            <div className="box mt-0">
              <p className="text-[15px] font-bold">이 조합은 시연 기록이 없어요</p>
              <p className="sub">기록을 미리 만들어 둔 조합만 바꿔 볼 수 있어요.</p>
            </div>
          )}
        </section>
      )}

      <BottomBar page="settings" go={go} cta={
        <button type="button" className="primary" disabled={(personal ? !changed || !r.personalTrip || saving : !match) || !!r.busy} onClick={apply}>
          {saving ? '저장 중…' : !changed ? '바뀐 설정이 없어요' : personal ? '이번 여행에 저장' : match ? '이대로 바꾸기　→' : '시연 기록에 없는 조합이에요'}
        </button>
      } />
    </>
  )
}
