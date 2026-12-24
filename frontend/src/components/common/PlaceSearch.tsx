import { MapPin } from 'lucide-react'
import { useId, useRef, useState } from 'react'
import { ApiError, searchPlaces, type Spot } from '../../services/api'
import { WaitButton } from './ui'

export type Found = Awaited<ReturnType<typeof searchPlaces>>

/** 찾은 장소와 다른 길. 고르기 전까지는 아무것도 저장하지 않는다 */
export function SpotList({ found, busy, onPick, onNationwide, onSkip }: {
  found: Found | null; busy: boolean; onPick: (spot: Spot) => void; onNationwide: () => void; onSkip?: () => void
}) {
  return (
    <div className="mt-2 grid gap-2">
      {found?.places.map((p) => (
        <button key={p.id} type="button" disabled={busy} onClick={() => onPick(p)} className="min-h-14 rounded-2xl bg-choice px-4 py-3 text-left">
          <b className="block text-[15px] leading-snug">{p.name}</b>
          {p.address !== p.name && <small className="mt-0.5 block text-[13px] font-medium text-sub">{p.address}</small>}
        </button>
      ))}
      <div className="flex flex-wrap items-center gap-x-5">
        {found?.area && <WaitButton busy={busy} onClick={onNationwide} className="link underline underline-offset-4">전국에서 찾기</WaitButton>}
        {onSkip && <button type="button" disabled={busy} onClick={onSkip} className="link underline underline-offset-4">장소 없이 이름만 넣기</button>}
        {!!found?.places.length && <small className="ml-auto text-xs text-sub">장소 검색 카카오</small>}
      </div>
    </div>
  )
}

/** 장소 칸. 이름이나 주소로 찾아 하나를 고른다. words는 사용자가 이 칸에 쓴 말이다 */
export function PlaceSearch({ label, note, start = '', picked, onPick, onSkip }: {
  label: string; note?: string; start?: string; picked?: Spot
  onPick: (spot: Spot | undefined, words: string) => void
  onSkip?: (words: string) => void // 있으면 장소 없이 넣는 길도 보여 준다
}) {
  const id = useId()
  const button = useRef<HTMLButtonElement>(null)
  const [text, setText] = useState(start)
  const [found, setFound] = useState<Found | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const words = text.trim()
  const write = (value: string) => { setText(value); setFound(null); setError(null) }

  async function find(nationwide = false) {
    if (matchMedia('(pointer: coarse)').matches) document.getElementById(id)?.blur() // 휴대폰은 글자판을 닫아야 결과가 보인다
    setBusy(true)
    setError(null)
    try {
      setFound(await searchPlaces(words, nationwide))
    } catch (e) {
      setFound(null)
      setError(e instanceof ApiError && e.status === 422 ? '장소 이름이나 주소로 써 주세요.' : '지금은 장소를 찾을 수 없어요. 잠시 뒤 다시 찾아 주세요.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      {picked ? <>
        <p className="text-sm font-semibold">{label}</p>
        <div className="mt-1.5 flex items-center gap-3 rounded-2xl bg-chosen-bg py-3 pr-2 pl-4 text-chosen ring-2 ring-chosen">
          <MapPin size={20} className="flex-none" aria-hidden />
          <span className="min-w-0 flex-1">
            <b className="block text-[15px] leading-snug">{picked.name}</b>
            {picked.address !== picked.name && <small className="mt-0.5 block text-[13px] text-sub">{picked.address}</small>}
          </span>
          <button type="button" aria-label="장소 바꾸기" onClick={() => onPick(undefined, words)} className="min-h-11 flex-none px-2 text-sm font-semibold underline underline-offset-4">바꾸기</button>
        </div>
      </> : <>
        <label htmlFor={id} className="text-sm font-semibold">{label}{note && <span className="ml-1.5 font-normal text-sub">{note}</span>}</label>
        <div className="mt-1.5 flex gap-2">
          {/* 쓰기만 하고 고르지 않은 채 넣으면 장소가 빠진다. 넣기 전에 알려 준다 */}
          <input id={id} ref={(el) => { el?.setCustomValidity(words && '찾기를 눌러 장소를 고르거나, 칸을 비워 주세요.') }}
            value={text} maxLength={50} readOnly={busy} enterKeyHint="search" placeholder="장소 이름이나 주소" className="field flex-1"
            onChange={(e) => write(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); button.current?.click() } }} />
          <WaitButton ref={button} busy={busy} disabled={!words} onClick={() => void find()} className="btn flex-none">찾기</WaitButton>
        </div>
      </>}
      <p role="status" className={picked ? 'sr-only' : error ? 'mt-2 text-sm text-warn' : found?.places.length ? 'mt-3 text-sm font-bold' : 'sub'}>
        {picked ? `${picked.name} 골랐어요`
          : error ?? (!found ? '쓴 말을 카카오에 보내 찾아요. 국내 장소만 나와요.'
            : found.places.length ? `${found.area || '전국'}에서 찾은 곳`
              : '찾은 곳이 없어요. 다른 이름이나 주소로 찾아 보세요. 국내 장소만 나와요.')}
      </p>
      {!picked && (found || error) && <SpotList found={found} busy={busy} onPick={(spot) => onPick(spot, words)} onNationwide={() => void find(true)}
        onSkip={onSkip && (() => { write(''); onSkip(words) })} />}
    </div>
  )
}
