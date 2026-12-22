import { ArrowLeft, Check, Coffee, Fish, Landmark, MapPin, Palette, ShoppingBag, Sparkles, Trees, Users, Utensils, Waves, type LucideIcon } from 'lucide-react'
import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { BottomBar, type PageProps } from '../components/common/ui'
import { addItem, API_URL, ApiError, getPlaceRecommendations, setOption } from '../services/api'
import { INTERESTS } from '../services/onboarding'
import { dayKey } from '../services/tripView'
import type { PlaceCategory, PlaceInfo, PlaceRecommendation, PlaceTaste, PriceTier } from '../types/records'

export const PLACE_ICON: Record<PlaceCategory, LucideIcon> = {
  history: Landmark, art: Palette, cafe: Coffee, food: Utensils, activity: Fish, shopping: ShoppingBag, sea: Waves, nature: Trees,
}
export const KINDS: { label: string; icon: LucideIcon; category?: PlaceCategory }[] = [
  ...INTERESTS.map(({ id, label }) => ({ label, icon: PLACE_ICON[id], category: id })), { label: '약속', icon: Users }, // 약속은 추천하지 않는다
]
const PRICE: Record<PriceTier, string> = { low: '1만 원 이하', mid: '3만 원 이하', high: '3만 원 넘게' }
// 장소 취향(#297)은 온보딩이 아니라 장소를 고르는 이 화면에서 묻는다. 머무는 시간 90·60·30분
const PACES: [PlaceTaste['pace'], string][] = [['slow', '느긋하게 90분'], ['normal', '보통 60분'], ['fast', '알차게 30분']]
const BUDGETS: [PlaceTaste['place_budget'], string][] = [['low', '1만 원 이하'], ['mid', '3만 원 이하'], ['high', '더 써도 돼요'], ['any', '상관없어요']]

/** 추천 상태: 안 부름(null)·부르는 중·실패·받은 목록 */
export type Recs = null | 'loading' | 'failed' | PlaceRecommendation[]

/** 추천을 부른다. 종류·시각을 빨리 바꾸면 늦게 온 이전 응답은 버리고 마지막 부름만 보여 준다. at이 없으면 비운다 */
export function placeLoader(show: (recs: Recs) => void, taste?: (t: PlaceTaste) => void, info?: (i: PlaceInfo) => void) {
  let last = 0
  return (at: string | null, category?: PlaceCategory, near?: string) => {
    const mine = ++last
    if (!at) return show(null)
    show('loading')
    getPlaceRecommendations(at, category, near).then((r) => r, () => 'failed' as const)
      .then((r) => {
        if (mine !== last) return
        if (r === 'failed') return show(r)
        show(r.places)
        taste?.({ pace: r.pace, place_budget: r.place_budget })
        info?.(r)
      })
  }
}

/** 속도·예산 고르기. 누르면 서버에 저장하고 추천을 다시 부른다 */
export function TasteRow({ taste, busy, onPick }: {
  taste: PlaceTaste | null; busy: boolean; onPick: (name: keyof PlaceTaste, value: string) => void
}) {
  const row = (name: keyof PlaceTaste, label: string, items: [string, string][]) => (
    <div role="group" aria-label={label} className="mt-3">
      <p className="mb-1.5 text-xs font-bold text-sub">{label}</p>
      <div className="grid gap-1.5" style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}>
        {items.map(([value, text]) => {
          const on = taste?.[name] === value
          return (
            <button key={value} type="button" aria-pressed={on} disabled={busy} onClick={() => !on && onPick(name, value)}
              className={`min-h-10 rounded-xl px-1 text-[13px] break-keep ${on ? 'bg-chosen-bg font-bold text-chosen ring-2 ring-chosen' : 'bg-choice text-ink'}`}>
              {text}
            </button>
          )
        })}
      </div>
    </div>
  )
  return <>{row('pace', '여행 속도', PACES)}{row('place_budget', '장소 예산', BUDGETS)}</>
}

/** 추천 카드 최대 3장. 이동시간이 가정값이면 꼭 '(가정)'을 붙인다 */
export function PlaceList({ title, recs, info, picked, onPick }: { title: string; recs: Recs; info?: PlaceInfo | null; picked?: string; onPick: (p: PlaceRecommendation) => void }) {
  if (!recs) return null
  if (recs === 'loading') return (
    <div className="mt-4 grid gap-2">
      <p role="status" className="text-sm font-bold">가까운 장소의 영업시간과 이동시간을 확인하고 있어요</p>
      {[0, 1, 2].map((i) => (
        <div key={i} aria-hidden className="grid h-[118px] animate-pulse content-center gap-2.5 rounded-2xl bg-choice p-4 motion-reduce:animate-none">
          <span className="h-4 w-2/5 rounded-full bg-white/80" /><span className="h-3 w-1/4 rounded-full bg-white/80" /><span className="h-3 w-4/5 rounded-full bg-white/80" />
        </div>
      ))}
    </div>
  )
  if (recs === 'failed') return <p role="status" className="mt-4 text-sm text-warn">추천을 불러오지 못했어요</p>
  if (!recs.length) return info?.need_area && !info.reason ? null
    : <p role="status" className="sub mt-4 text-sm break-keep">{info?.reason ?? '자료 없음'} · 직접 입력해서 넣을 수 있어요</p>
  return (
    <div role="group" aria-label={title} className="mt-4 grid gap-2">
      <div>
        <p className="text-sm font-bold">{title}</p>
        {info && <p className="sub mt-0.5 text-xs break-keep">{info.live
          ? `${info.area} 근처에서 ${info.total}곳을 찾아, 이 시각에 갈 만한 곳을 골랐어요. 장소·이동 카카오, 영업시간 Google`
          : `예시 장소 ${info.total}곳 중 시간과 예산이 맞는 ${info.available}곳에서 골랐어요`}</p>}
      </div>
      {recs.slice(0, 3).map((p, i) => {
        const on = p.id === picked
        const travel = p.travel_min == null ? '이동시간 미확인' : `${info?.live ? '차로' : '예상 이동'} ${p.travel_min}분${p.travel_assumed ? '(가정)' : ''}`
        return (
          <button key={p.id} type="button" aria-pressed={on} onClick={() => onPick(p)} style={{ animationDelay: `${i * 130}ms`, animationFillMode: 'backwards' }}
            className={`fade-in motion-reduce:animate-none! relative flex flex-col items-start rounded-2xl p-4 text-left ${on ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-choice text-ink'}`}>
            {on && <Check size={18} strokeWidth={3} className="absolute top-4 right-4" aria-hidden />}
            <b className="text-base break-keep">{p.name}</b>
            <small className="mt-0.5 flex items-center gap-1 text-xs text-sub"><MapPin size={12} aria-hidden />{p.location}</small>
            <small className="mt-1 text-xs text-sub">머무는 시간 {p.duration_min}분 · {travel} · {p.price_tier ? PRICE[p.price_tier] : '가격 정보 없음'}</small>
            {p.hours_known !== undefined && <small className="mt-1 text-xs text-sub">{!p.hours_known ? '영업시간 미확인' : p.opens ? `영업 ${p.opens}~${p.closes}` : '24시간 영업'}</small>}
            {p.match && <small className="mt-1 text-xs font-bold text-chosen">관심사({p.match})와 맞아요</small>}
          </button>
        )
      })}
    </div>
  )
}

const field = 'min-h-[52px] w-full min-w-0 rounded-2xl border border-field bg-white px-4 text-base'

/** 예약이 없을 때 일정을 직접 넣는다(#167). 겹치거나 지난 시각은 서버가 막고 이유를 알려 준다 */
export function AddItemPage({ r, go, onDone }: PageProps & { onDone: (p: 'chat' | 'itinerary') => void }) {
  const v = r.view!
  const days = v.items.flatMap((i) => i.arrive ?? i.pickup_at ?? i.at ?? i.checkin_until ?? []).map((at) => dayKey(at, v.tz)).sort()
  const [kind, setKind] = useState('')
  const [entry, setEntry] = useState<{ name: string; place_id?: string }>({ name: '' }) // 이름을 직접 고치면 place_id는 풀린다
  const name = entry.name
  const [recs, setRecs] = useState<Recs>(null)
  const [taste, setTaste] = useState<PlaceTaste | null>(null) // 첫 추천 응답에서 받은 지금 값
  const [info, setInfo] = useState<PlaceInfo | null>(null)
  const [near, setNear] = useState('') // 직접 쓴 지역. 비면 앞뒤 일정 근처에서 찾는다
  const [region, setRegion] = useState('')
  const [changing, setChanging] = useState(false)
  const [saving, setSaving] = useState(false)
  const [reload, setReload] = useState(0)
  const load = useMemo(() => placeLoader(setRecs, setTaste, setInfo), [])
  const [day, setDay] = useState(days.at(-1) ?? '')
  const [time, setTime] = useState('10:00')
  const [added, setAdded] = useState<string[]>([])
  // 날짜·시각만 바꾸면 고른 장소(place_id)를 그대로 보내 서버가 영업시간·겹침을 다시 검사한다(#303 리뷰).
  // 속도·예산을 바꾸면 머무는 시간·가격 조건이 달라져 추천에서 채운 이름까지 지우고 다시 고르게 한다
  const unpick = () => setEntry((e) => (e.place_id ? { name: '' } : e))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const category = KINDS.find((k) => k.label === kind)?.category

  // 시연 모드(API_URL 없음)와 약속은 추천을 부르지 않는다. 일정을 넣으면(added) 그 자리·장소가 빠지게 다시 부른다
  const addedCount = added.length
  // 추천은 '장소 추천 받기'를 눌렀을 때만 펼친다(처음 화면은 직접 입력만 보여 가볍게)
  const [open, setOpen] = useState(false)
  const canRecommend = !!API_URL && kind !== '약속'
  const recommending = canRecommend && open
  useEffect(() => { load(recommending && day && time ? `${day}T${time}` : null, category, near) }, [load, recommending, day, time, category, near, addedCount, reload])

  async function pickTaste(name: keyof PlaceTaste, value: string) {
    setSaving(true)
    setError(null)
    try {
      await setOption(name, value)
      setTaste((t) => t && { ...t, [name]: value })
      unpick() // 머무는 시간·예산이 바뀌면 고른 장소도 다시 고른다
      setReload((n) => n + 1)
    } catch {
      setError('취향을 저장하지 못했어요. 잠시 뒤 다시 눌러 주세요.')
    } finally {
      setSaving(false)
    }
  }

  const askArea = recommending && !!info?.live && Array.isArray(recs) && (changing || !!info.need_area)
  function findNear() {
    if (!region.trim()) return
    setChanging(false)
    unpick()
    setNear(region.trim())
  }

  async function add(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await addItem(name, `${day}T${time}`, entry.place_id, near)
      r.sync(res.trip)
      setAdded([...added, res.message])
      setEntry({ name: '' })
    } catch (err) {
      setError(err instanceof ApiError && err.status === 400 ? err.message : '일정을 추가하지 못했어요. 잠시 뒤 다시 시도해 주세요.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="fade-in">
        <button type="button" className="link flex min-h-11 items-center gap-1" onClick={() => go('chat')}><ArrowLeft size={18} aria-hidden /> 루티로</button>
        <h1>무엇을 하고 싶어요?</h1>
        <p className="sub">골라서 시간만 정하면 일정에 넣어 드려요.</p>

        <form onSubmit={add}>
          <div role="group" aria-label="일정 종류" className="mt-5 grid grid-cols-3 gap-2">
            {KINDS.map(({ label, icon: Icon }) => {
              const on = kind === label
              return (
                <button key={label} type="button" aria-pressed={on} onClick={() => { setKind(on ? '' : label); setEntry({ name: on ? '' : label }) }}
                  className={`flex min-h-[68px] flex-col items-center justify-center gap-1.5 rounded-2xl text-[13px] ${on ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-choice text-ink'}`}>
                  <Icon size={22} strokeWidth={1.8} aria-hidden />{label}
                </button>
              )
            })}
          </div>
          {canRecommend && (
            <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="link mt-4 flex min-h-11 items-center gap-1 text-sm">
              <Sparkles size={16} aria-hidden />{open ? '추천 닫기' : '장소 추천 받기'}
            </button>
          )}
          {recommending && <TasteRow taste={taste} busy={saving} onPick={pickTaste} />}
          {askArea ? (
            <div className="mt-4">
              <label className="text-sm font-bold">어느 지역에서 찾을까요?
                <input value={region} maxLength={40} placeholder="예: 부산 해운대" onChange={(e) => setRegion(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); findNear() } }} className={`${field} mt-2 font-normal`} />
              </label>
              <button type="button" disabled={!region.trim()} onClick={findNear} className="mt-2 min-h-11 w-full rounded-2xl bg-choice text-sm font-bold disabled:opacity-45">이 지역에서 찾기</button>
            </div>
          ) : recommending && info?.live && Array.isArray(recs) && (
            <button type="button" className="link mt-3 min-h-11 text-sm" onClick={() => setChanging(true)}>다른 지역에서 찾기</button>
          )}
          <PlaceList title={category ? `${kind} 추천` : '취향에 맞는 추천'} recs={recs} info={info} picked={entry.place_id} onPick={(p) => setEntry({ name: p.name, place_id: p.id })} />
          <label className="mt-4 block text-sm font-bold">일정 이름
            <input required maxLength={50} value={name} onChange={(e) => setEntry({ name: e.target.value })} placeholder="예: 제주시 협재해변 산책" aria-describedby="name-hint" className={`${field} mt-2 font-normal`} />
          </label>
          <p id="name-hint" className="sub">야외 일정은 지역도 함께 적으면 날씨를 살펴 드려요.</p>
          <div className="mt-4 grid grid-cols-2 gap-2.5">
            <label className="text-sm font-bold">날짜
              <input type="date" required min={days[0]} value={day} onChange={(e) => setDay(e.target.value)} className={`${field} mt-2 font-normal`} />
            </label>
            <label className="text-sm font-bold">시각
              <input type="time" required value={time} onChange={(e) => setTime(e.target.value)} className={`${field} mt-2 font-normal`} />
            </label>
          </div>
          {error && <p role="alert" className="mt-3 text-sm text-warn">{error}</p>}
          <button type="submit" disabled={busy || !name.trim()} className="mt-4 min-h-[52px] w-full rounded-2xl border border-primary text-primary disabled:opacity-45">
            {busy ? '넣고 있어요' : '일정에 넣기'}
          </button>
        </form>

        <ul aria-live="polite" className="mt-5">
          {added.map((text, i) => (
            <li key={i} className="flex gap-2 border-b border-line py-3 text-sm"><Check size={18} className="flex-none text-primary" aria-hidden />{text}</li>
          ))}
        </ul>
      </div>
      <BottomBar page="chat" go={go} cta={added.length
        ? <button type="button" className="primary" onClick={() => onDone('itinerary')}>{added.length}개 넣었어요 · 내 일정 보기</button>
        : <button type="button" className="link min-h-11 w-full text-center" onClick={() => onDone('chat')}>나중에 할게요</button>} />
    </>
  )
}
