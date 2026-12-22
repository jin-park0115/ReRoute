import { ArrowLeft, Camera, Check, Coffee, Landmark, ShoppingBag, Users, Utensils, Waves } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { BottomBar, type PageProps } from '../components/common/ui'
import { addItem, ApiError } from '../services/api'
import { dayKey } from '../services/tripView'

const KINDS = [
  { label: '맛집', icon: Utensils }, { label: '카페', icon: Coffee }, { label: '바다', icon: Waves },
  { label: '관광지', icon: Landmark }, { label: '사진 명소', icon: Camera }, { label: '쇼핑', icon: ShoppingBag }, { label: '약속', icon: Users },
]
const field = 'min-h-[52px] w-full min-w-0 rounded-2xl border border-field bg-white px-4 text-base'

/** 예약이 없을 때 일정을 직접 넣는다(#167). 겹치거나 지난 시각은 서버가 막고 이유를 알려 준다 */
export function AddItemPage({ r, go, onDone }: PageProps & { onDone: (p: 'chat' | 'itinerary') => void }) {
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
        <button type="button" className="link flex min-h-11 items-center gap-1" onClick={() => go('chat')}><ArrowLeft size={18} aria-hidden /> 루티로</button>
        <h1>무엇을 하고 싶어요?</h1>
        <p className="sub">골라서 시간만 정하면 일정에 넣어 드려요.</p>

        <form onSubmit={add}>
          <div role="group" aria-label="일정 종류" className="mt-5 grid grid-cols-4 gap-2">
            {KINDS.map(({ label, icon: Icon }) => {
              const on = name === label
              return (
                <button key={label} type="button" aria-pressed={on} onClick={() => setName(on ? '' : label)}
                  className={`flex min-h-[68px] flex-col items-center justify-center gap-1.5 rounded-2xl text-[13px] ${on ? 'bg-chosen-bg text-chosen ring-2 ring-chosen' : 'bg-choice text-ink'}`}>
                  <Icon size={22} strokeWidth={1.8} aria-hidden />{label}
                </button>
              )
            })}
          </div>
          <label className="mt-4 block text-sm font-bold">일정 이름
            <input required maxLength={50} value={name} onChange={(e) => setName(e.target.value)} placeholder="예: 제주시 협재해변 산책" aria-describedby="name-hint" className={`${field} mt-2 font-normal`} />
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
