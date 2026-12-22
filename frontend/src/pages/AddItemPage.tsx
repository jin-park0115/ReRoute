import { Camera, Check, Coffee, Landmark, ShoppingBag, Users, Utensils, Waves } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { BackLink, BottomBar, type PageProps } from '../components/common/ui'
import { addItem, ApiError } from '../services/api'
import { dayKey } from '../services/tripView'

const KINDS = [
  { label: '맛집', icon: Utensils }, { label: '카페', icon: Coffee }, { label: '바다', icon: Waves },
  { label: '관광지', icon: Landmark }, { label: '사진 명소', icon: Camera }, { label: '쇼핑', icon: ShoppingBag }, { label: '약속', icon: Users },
]
const PLACEHOLDER = '예: 제주시 협재해변 산책'

/** 예약이 없을 때 일정을 직접 넣는다(#167). 겹치거나 지난 시각은 서버가 막고 이유를 알려 준다 */
export function AddItemPage({ r, go, from, onDone }: PageProps & { from: 'chat' | 'itinerary'; onDone: (p: 'chat' | 'itinerary') => void }) {
  const v = r.view!
  const days = v.items.flatMap((i) => i.arrive ?? i.pickup_at ?? i.at ?? i.checkin_until ?? []).map((at) => dayKey(at, v.tz)).sort()
  const [name, setName] = useState('')
  const [day, setDay] = useState(days.at(-1) ?? '')
  const [time, setTime] = useState('10:00')
  const [added, setAdded] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function add(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await addItem(name, `${day}T${time}`)
      r.sync(res.trip)
      setAdded([...added, res.message])
      setName('')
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
          <div role="group" aria-label="일정 종류" className="mt-5 grid grid-cols-4 gap-2">
            {KINDS.map(({ label, icon: Icon }) => {
              const on = name === label
              return (
                <button key={label} type="button" aria-pressed={on} onClick={() => setName(on ? '' : label)}
                  className={`flex min-h-[72px] flex-col items-center justify-center gap-1.5 rounded-2xl text-[13px] ${on ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-choice font-medium text-ink'}`}>
                  <Icon size={22} strokeWidth={1.8} aria-hidden />{label}
                </button>
              )
            })}
          </div>
          <label className="mt-6 block text-sm font-semibold">일정 이름
            <input required maxLength={50} value={name} onChange={(e) => setName(e.target.value)} placeholder={PLACEHOLDER} aria-describedby="name-hint" className="field mt-1.5" />
          </label>
          <p id="name-hint" className="sub">지역을 함께 적으면 날씨도 챙겨 드려요.</p>
          <div className="mt-5 grid grid-cols-2 gap-2.5">
            <label className="text-sm font-semibold">날짜
              <input type="date" required min={days[0]} value={day} onChange={(e) => setDay(e.target.value)} className="field mt-1.5" />
            </label>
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
        <button type="submit" form="add-item" disabled={busy || !name.trim()} className="primary">{busy ? '넣고 있어요' : '일정에 넣기'}</button>
        <button type="button" className="link w-full text-center text-sub" onClick={() => onDone(added.length ? 'itinerary' : 'chat')}>
          {added.length ? `${added.length}개 넣었어요 · 내 일정 보기` : '나중에 할게요'}</button>
      </>} />
    </>
  )
}
