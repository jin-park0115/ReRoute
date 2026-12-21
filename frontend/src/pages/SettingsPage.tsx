import { ArrowLeft } from 'lucide-react'
import { useEffect, useState } from 'react'
import { BottomBar, Busy, ErrorState, type PageProps } from '../components/common/ui'
import { Choice, Field, Toggle } from '../components/settings/controls'
import { TravelMemory } from '../components/settings/TravelMemory'
import { API_URL, clearMemory, finishOnboarding, saveOptions, setOption, type OnboardingTrip } from '../services/api'
import { changedOptions, type Traveler } from '../services/onboarding'
import { altArrival, altCost, altName, deriveView, optionVariants, ro, sameOptions, won, type Trip } from '../services/tripView'
import { personal } from '../services/session'
import { accountEmail } from '../services/googleAuth'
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
const BUFFER = [0, 15, 30].map((value) => ({ value, label: value ? `${value}분` : '없음' }))
const STYLE = [{ value: 'compare', label: '후보를 비교할게요' }, { value: 'pick', label: '루티가 골라 줘요' }] as const
const BUDGET_CHIPS = [10000, 30000, 50000]

/** 그 기록의 첫 소식 처리 직후 추천과 제외된 대안. 값은 기록 그대로 */
function outcome(run: Run, trip: Trip) {
  const v = deriveView(run, Math.min(1, run.record.steps.length), trip)
  const alts = v.offer?.alternatives ?? []
  return { tz: v.tz, rec: alts.find((a) => a.id === v.offer?.recommended), excluded: alts.filter((a) => !a.pass) }
}

type Draft = UserOptions & Traveler
function settingsFor(base: UserOptions, server: OnboardingTrip): Draft {
  return { ...base, preferred_transport: 'any', allow_flight_change: true, notify_by: 'app',
    decide_style: 'compare', buffer_min: 0, ...server.traveler }
}

/** 서버가 지금 추천하는 이동 방법과 상태 */
function nowText(t: OnboardingTrip, trip: Trip) {
  const p = t.proposals.at(-1)
  const id = p?.status === 'rejected' ? t.preferences_log.at(-1)?.chosen : p?.alternative_id
  const name = id && (trip.alternatives.find((a) => a.id === id)?.name ?? id.replace('ALT-FLIGHT-', ''))
  if (!p || p.status === 'withdrawn' || !name) return { label: '지금 추천', name: '없음', note: '지금 추천할 이동 방법이 없어요.' }
  return p.status === 'pending_approval' ? { label: '이 설정으로 추천해요', name, note: '설정을 바꿔 저장하면 추천을 다시 계산해요.' }
    : { label: '이미 정한 이동 방법', name, note: '설정을 바꿔도 이미 정한 방법은 그대로예요.' }
}
type Props = PageProps & { toast: (t: string) => void }

/** 설정(#109). 서버를 쓰면 온보딩에서 고른 취향을 읽고 저장한다(#167). 안 쓰면 같은 옵션으로 미리 돌린 기록으로 미리 보기만 한다 */
export function SettingsPage(props: Props) {
  const live = personal || (!!API_URL && !props.demo)
  const [server, setServer] = useState<OnboardingTrip | null | 'loading' | 'failed'>(live ? 'loading' : null)
  // 서버가 늦거나 실패해도 기록으로 열지 않는다: 거기서 바꾸면 다음에 서버가 초기화되어 취향·넣은 일정이 지워진다
  const load = () => {
    setServer('loading')
    props.r.openChat().then(setServer, () => setServer('failed'))
  }
  useEffect(() => { if (live) load() }, []) // 화면을 열 때 한 번만 읽는다
  if (server === 'loading') return <><AccountLink /><Busy text="여행 설정을 불러오고 있어요. 서버가 쉬고 있었다면 1분쯤 걸려요" /><BottomBar page="settings" go={props.go} /></>
  if (server === 'failed') return <><AccountLink /><ErrorState onRetry={load} /><BottomBar page="settings" go={props.go} /></>
  return <SettingsForm {...props} server={server} onSaved={setServer} />
}

function AccountLink() {
  if (!personal) return null
  const email = accountEmail()
  return <a href="?account" className="mt-4 flex min-h-16 items-center gap-3 rounded-2xl bg-chosen-bg p-4">
    <span className="min-w-0 flex-1">
      <b className="block truncate">{email || '게스트로 이용 중'}</b>
      <span className="text-sm text-sub">{email ? '계정 관리 및 로그아웃' : 'Google로 로그인하거나 이 여행 연결하기'}</span>
    </span>
    <ArrowLeft className="rotate-180 text-primary" size={18} aria-hidden />
  </a>
}

function SettingsForm({ r, trip, go, toast, server, onSaved }: Props & { server: OnboardingTrip | null; onSaved: (t: OnboardingTrip) => void }) {
  const v = r.view!
  const recorded = r.run?.entry.options
  const current: Draft | undefined = recorded && server ? settingsFor(recorded, server) : recorded
  const [draft, setDraft] = useState<Draft | undefined>(current)
  const [saving, setSaving] = useState<'saving' | 'failed' | null>(null)
  const [askClear, setAskClear] = useState(false)
  const unsaved = !!(current && draft && changedOptions(current, draft).length)
  const memory = server?.instance_id && <TravelMemory trip={server} disabled={saving === 'saving' || unsaved}
    onSaved={t => {
      onSaved(t)
      r.sync(t)
      if (recorded) setDraft(settingsFor(recorded, t))
      toast('저장했어요.')
    }} />
  if (server?.expires_at) return <><h1>여행 설정</h1><AccountLink />{memory}<BottomBar page="settings" go={go} /></>
  if (!current || !draft) {
    return (
      <>
        <h1>여행 설정</h1>
        <AccountLink />
        {memory}
        <p className="sub">이 장면에는 설정 정보가 없어요.</p>
        <BottomBar page="settings" go={go} />
      </>
    )
  }
  const set = <K extends keyof Draft>(k: K, val: Draft[K]) => setDraft({ ...draft, [k]: val })
  const now = server && nowText(server, trip)
  const edits = changedOptions(current, draft)
  const changed = server ? unsaved : !sameOptions(current, draft)
  const match = changed && !server ? optionVariants(r.runs, r.runId).find((x) => sameOptions(x.entry.options!, draft)) : undefined
  const before = r.run && outcome(r.run, trip)
  const after = match && outcome(match, trip)
  const recName = (o?: ReturnType<typeof outcome>) => (o?.rec ? altName(trip, o.rec) : '추천 없음')

  const apply = () => {
    if (!match) return
    r.select(match.entry.id, 1)
    toast(after?.rec ? `설정을 바꿨어요 · 추천: ${recName(after)}` : '설정을 바꿨어요')
  }

  /** 저장하면 승인 전인 추천을 서버가 다시 계산한다. 여행을 초기화하지 않아 대화와 넣은 일정은 남는다 */
  const save = async (clear = false) => {
    setSaving('saving')
    try {
      let t: OnboardingTrip
      if (clear) t = await clearMemory()
      else if (personal) t = await saveOptions(Object.fromEntries(edits))
      else {
        for (const [name, value] of edits) await setOption(name, value)
        t = await finishOnboarding()
      }
      setAskClear(false)
      const { label, name } = nowText(t, trip)
      const synced = r.sync(t)
      toast(clear ? '이번 여행의 선호 기억을 지웠어요.' : synced ? `저장했어요 · ${label}: ${name}` : '저장했어요 · 지금 보는 화면의 추천은 그대로예요')
      onSaved(t)
      setSaving(null)
    } catch {
      setSaving('failed')
    }
  }

  return (
    <>
      <button type="button" className="link flex items-center gap-1" onClick={() => go('home')}>
        <ArrowLeft size={18} aria-hidden /> 홈으로
      </button>
      <h1>여행 설정</h1>
      <AccountLink />
      {server && <a className="link inline-flex min-h-11 items-center" href="?view=onboarding">여행 취향 다시 고르기</a>}
      {memory}
      {server?.instance_id && <h2 className="mt-6">이번 여행에만 적용</h2>}
      {server?.instance_id && unsaved && <p className="sub">여행별 변경을 저장한 뒤 공통 취향을 바꿀 수 있어요.</p>}
      {server?.instance_id && (
        <section className="box">
          <h2>이번 여행의 선호 기억</h2>
          <p className="sub">거절 기록 {server.preferences_log.length}건 · 같은 이유로 두 번 거절하면 선택한 대안을 먼저 추천해요.</p>
          {askClear ? <>
            <p className="mt-3 text-sm">거절 기록만 지울까요? 예산과 환승 설정, 승인한 일정은 유지돼요.</p>
            <button className="link mr-5" disabled={saving === 'saving'} onClick={() => save(true)}>기억 지우기</button>
            <button className="link" disabled={saving === 'saving'} onClick={() => setAskClear(false)}>취소</button>
          </> : !!server.preferences_log.length &&
            <button className="link mt-2" disabled={saving === 'saving'} onClick={() => setAskClear(true)}>선호 기억 삭제</button>}
        </section>
      )}
      {!server && <p className="sub">바꾸기 전에 추천이 어떻게 달라지는지 먼저 보여 드려요.</p>}
      {now && (
        <div className="mt-3 rounded-[18px] bg-chosen-bg p-4">
          <small className="text-[13px] text-chosen">{now.label}</small>
          <b className="block text-lg">{now.name}</b>
          <p className="sub">{now.note}</p>
        </div>
      )}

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
              <button key={n} type="button" aria-pressed={draft.max_extra_cost === n} onClick={() => set('max_extra_cost', n)}
                className={`min-h-9 rounded-full px-3 text-[13px] font-semibold ${draft.max_extra_cost === n ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-chip'}`}>{won(n)}</button>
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
        {server && (
          <>
            <Field label="추천 방식" hint="이동 방법을 고를 때 먼저 보여 드리는 방식이에요. 승인은 늘 직접 해요.">
              <Choice name="추천 방식" value={draft.decide_style!} items={[...STYLE]} onChange={(s) => set('decide_style', s)} />
            </Field>
            <Field label="일정 사이 여유" hint="일정을 넣거나 옮길 때 이보다 빠듯하면 알려 드려요.">
              <Choice name="일정 사이 여유" value={draft.buffer_min!} items={BUFFER} onChange={(n) => set('buffer_min', n)} />
            </Field>
            {server.instance_id && <Toggle label="운전할 수 있어요" checked={draft.can_drive ?? false} onChange={b => set('can_drive', b)} />}
          </>
        )}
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

      {changed && !server && (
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

      <BottomBar page="settings" go={go} cta={server ? (
        <>
          {saving === 'failed' && <p role="alert" className="mb-2 text-center text-sm text-warn">저장하지 못했어요. 다시 눌러 주세요.</p>}
          <button type="button" className="primary" disabled={!changed || saving === 'saving'} onClick={() => save()}>
            {saving === 'saving' ? '저장하고 있어요' : changed ? personal ? '이번 여행에만 저장' : '저장하기' : '저장된 설정이에요'}
          </button>
        </>
      ) : (
        <button type="button" className="primary" disabled={!match || !!r.busy} onClick={apply}>
          {!changed ? '바뀐 설정이 없어요' : match ? '이대로 바꾸기　→' : '시연 기록에 없는 조합이에요'}
        </button>
      )} />
    </>
  )
}
