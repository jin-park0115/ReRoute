import { Check, Coffee, Fish, Landmark, MapPin, Palette, ShoppingBag, Sparkles, Trees, Users, Utensils, Waves, type LucideIcon } from 'lucide-react'
import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { DateField } from '../components/common/DateField'
import { PlaceSearch } from '../components/common/PlaceSearch'
import { BackLink, BottomBar, WaitButton, type PageProps } from '../components/common/ui'
import { addItem, API_URL, ApiError, getPlaceRecommendations, setOption, type Spot } from '../services/api'
import { INTERESTS } from '../services/onboarding'
import { dayKey } from '../services/tripView'
import type { PlaceCategory, PlaceInfo, PlaceRecommendation, PlaceTaste, PriceTier } from '../types/records'

export const PLACE_ICON: Record<PlaceCategory, LucideIcon> = {
  history: Landmark, art: Palette, cafe: Coffee, food: Utensils, activity: Fish, shopping: ShoppingBag, sea: Waves, nature: Trees,
}
export const KINDS: { label: string; icon: LucideIcon; category?: PlaceCategory }[] = [
  ...INTERESTS.map(({ id, label }) => ({ label, icon: PLACE_ICON[id], category: id })), { label: '약속', icon: Users }, // 약속은 추천하지 않는다
]
const PLACEHOLDER = '예: 제주시 협재해변 산책'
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
      <p className="mb-1.5 text-[13px] font-bold text-sub">{label}</p>
      <div className="grid gap-1.5" style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}>
        {items.map(([value, text]) => {
          const on = taste?.[name] === value
          return (
            <button key={value} type="button" aria-pressed={on} disabled={busy} onClick={() => !on && onPick(name, value)}
              className={`min-h-11 rounded-xl px-1 text-[13px] break-keep ${on ? 'bg-chosen-bg font-bold text-chosen ring-2 ring-chosen' : 'bg-choice text-ink'}`}>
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
    : <p role="status" className="sub mt-4 text-sm break-keep">{info?.reason && info.reason !== '자료 없음' ? info.reason : '조건에 맞는 장소를 찾지 못했어요'} · 직접 입력해서 넣을 수 있어요</p>
  return (
    <div role="group" aria-label={title} className="mt-4 grid gap-2">
      <div>
        <p className="text-sm font-bold">{title}</p>
        {info && <p className="sub mt-0.5 text-[13px] break-keep">{info.live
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
            <small className="mt-0.5 flex items-center gap-1 text-[13px] text-sub"><MapPin size={12} aria-hidden />{p.location}</small>
            <small className="mt-1 text-[13px] text-sub">머무는 시간 {p.duration_min}분 · {travel} · {p.price_tier ? PRICE[p.price_tier] : '가격 정보 없음'}</small>
            {p.hours_known !== undefined && <small className="mt-1 text-[13px] text-sub">{!p.hours_known ? '영업시간 미확인' : p.opens ? `영업 ${p.opens}~${p.closes}` : '24시간 영업'}</small>}
            {p.match && <small className="mt-1 text-[13px] font-bold text-chosen">관심사({p.match})와 맞아요</small>}
          </button>
        )
      })}
    </div>
  )
}


/** 넣을 일정. place_id는 추천에서, spot은 직접 찾아 고른 장소다. filled는 찾은 말로 채워 둔 이름 */
export type Entry = { name: string; place_id?: string; spot?: Spot; filled?: string }

/** 장소를 찾은 말로 이름을 채운다. 사용자가 따로 쓴 이름은 그대로 두고, 주소로 찾은 곳은 고른 종류('약속')를 이름으로 남긴다 */
export function fillName({ name, filled }: Entry, kind: string, words: string, spot?: Spot): Entry {
  const byAddress = !!spot && spot.name === spot.address
  return !name.trim() || name === filled || (name === kind && !byAddress) ? { name: words, spot, filled: words } : { name, spot, filled }
}

/** 예약이 없을 때 일정을 직접 넣는다(#167). 겹치거나 지난 시각은 서버가 막고 이유를 알려 준다 */
export function AddItemPage({ r, go, from, onDone }: PageProps & { from: 'chat' | 'itinerary'; onDone: (p: 'chat' | 'itinerary') => void }) {
  const v = r.view!
  const days = v.items.flatMap((i) => i.arrive ?? i.pickup_at ?? i.at ?? i.checkin_until ?? []).map((at) => dayKey(at, v.tz)).sort()
  const [kind, setKind] = useState('')
  const [entry, setEntry] = useState<Entry>({ name: '' }) // 이름을 직접 고치면 추천에서 고른 장소만 풀린다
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
      const res = await addItem(name, `${day}T${time}`, entry.spot ? { place_id: entry.spot.id, query: entry.spot.query, category }
        : { place_id: entry.place_id, near: (entry.place_id && near) || undefined, category })
      r.sync(res.trip)
      setAdded([...added, res.message])
      setEntry({ name: '' })
      if (!open) setKind('') // 고른 종류가 다음 일정에 붙지 않게. 추천을 펼쳤으면 같은 종류를 이어서 고른다
    } catch (err) {
      setError(err instanceof ApiError && err.status === 400 ? err.message : '일정을 추가하지 못했어요. 잠시 뒤 다시 시도해 주세요.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="fade-in">
        <BackLink onClick={() => onDone('chat')}>{from === 'chat' ? '루티' : '내 일정'}</BackLink>
        <h1>어떤 일정을 넣을까요?</h1>

        <form id="add-item" onSubmit={add}>
          <div role="group" aria-label="일정 종류" className="mt-5 grid grid-cols-3 gap-2">
            {KINDS.map(({ label, icon: Icon }) => {
              const on = kind === label
              return (
                <button key={label} type="button" aria-pressed={on} onClick={() => { setKind(on ? '' : label); if (!entry.spot) setEntry({ name: on ? '' : label }) }}
                  className={`flex min-h-[72px] flex-col items-center justify-center gap-1.5 rounded-2xl text-[13px] ${on ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-choice font-medium text-ink'}`}>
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
              <label className="text-sm font-semibold">어느 지역에서 찾을까요?
                <input value={region} maxLength={40} placeholder="예: 부산 해운대" onChange={(e) => setRegion(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); findNear() } }} className="field mt-1.5" />
              </label>
              <button type="button" disabled={!region.trim()} onClick={findNear} className="mt-2 min-h-11 w-full rounded-2xl bg-choice text-sm font-bold disabled:opacity-45">이 지역에서 찾기</button>
            </div>
          ) : recommending && info?.live && Array.isArray(recs) && (
            <button type="button" className="link mt-3 min-h-11 text-sm" onClick={() => setChanging(true)}>다른 지역에서 찾기</button>
          )}
          <PlaceList title={category ? `${kind} 추천` : '취향에 맞는 추천'} recs={recs} info={info} picked={entry.place_id} onPick={(p) => setEntry({ name: p.name, place_id: p.id })} />
          {API_URL && !entry.place_id && <div className="mt-6">
            <PlaceSearch key={addedCount} label="어디로 가나요?" note="안 정해도 돼요" picked={entry.spot}
              onPick={(spot, words) => setEntry(spot ? fillName(entry, kind, words, spot) : { ...entry, spot })}
              onSkip={(words) => setEntry(fillName(entry, kind, words))} />
          </div>}
          <label className="mt-6 block text-sm font-semibold">일정 이름
            <input required maxLength={50} value={name} onChange={(e) => setEntry({ ...entry, name: e.target.value, place_id: undefined })} placeholder={PLACEHOLDER} aria-describedby="name-hint" className="field mt-1.5" />
          </label>
          {!entry.spot && <p id="name-hint" className="sub">장소를 고르거나 이름에 지역을 적으면 날씨도 챙겨 드려요.</p>}
          <div className="mt-5 grid grid-cols-2 gap-2.5">
            <DateField label="날짜" title="어느 날 일정인가요?" min={days[0]} value={{ start: day, end: '' }} onChange={(p) => setDay(p.start)} />
            <label className="text-sm font-semibold">시각
              <input type="time" required value={time} onChange={(e) => setTime(e.target.value)} className="field mt-1.5" />
            </label>
          </div>
          {error && <p role="alert" className="mt-4 rounded-2xl bg-warn-bg p-4 text-sm text-warn">{error}</p>}
        </form>

        <ul aria-live="polite" className="mt-5">
          {added.map((text, i) => (
            <li key={i} className="flex gap-2 border-b border-line py-3 text-sm"><Check size={18} className="flex-none text-primary" aria-hidden />{text}</li>
          ))}
        </ul>
      </div>
      <BottomBar page={from} go={go} cta={<>
        <WaitButton type="submit" form="add-item" busy={busy} disabled={!name.trim() || !day} className="primary">{busy ? '넣고 있어요' : '일정에 넣기'}</WaitButton>
        <button type="button" className="link w-full text-center text-sub" onClick={() => onDone(added.length ? 'itinerary' : 'chat')}>
          {added.length ? `${added.length}개 넣었어요 · 내 일정 보기` : '나중에 할게요'}</button>
      </>} />
    </>
  )
}
