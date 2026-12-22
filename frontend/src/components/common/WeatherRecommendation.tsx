import { LoaderCircle } from 'lucide-react'
import { useState } from 'react'
import type { Weather } from '../../hooks/useWeather'
import { ApiError, confirmCard, getTrip, isOpenTrip, type OnboardingTrip, type WeatherAsk } from '../../services/api'
import type { WeatherPanelStatus, WeatherPick } from '../../types/records'
import { Badge } from './ui'

const SELECTION: Partial<Record<WeatherPick['selection'], string>> = { agent: '루티 추천', safety: '안전 우선' } // 규칙이 고른 것은 '자세히'에 적는다
const button = 'min-h-11 flex-1 rounded-xl border border-field bg-white px-3 disabled:opacity-45'

/** 비·강풍 예보가 있는 야외 일정에 루티가 고른 대응 하나. 이유와 주의는 첫 줄만, 나머지는 WeatherNotice의 '자세히'에 있다 */
export function WeatherRecommendation({ watch, weather, busy, onTrip }: {
  watch: WeatherPanelStatus['watches'][number]
  weather: Pick<Weather, 'recommend' | 'recommendState'>
  busy?: boolean
  onTrip: (trip: OnboardingTrip) => unknown
}) {
  const [retrying, setRetrying] = useState('') // 이유를 적는 중인 카드
  const [feedback, setFeedback] = useState('')
  const [working, setWorking] = useState(false)
  const [message, setMessage] = useState('')
  const rec = watch.recommend
  if (!rec) return null
  const { status, key } = rec
  const { asking, disabled, note } = weather.recommendState(watch)
  const off = disabled || working || !!busy
  const card = status === 'ready' ? rec.card : null
  const loading = asking ? asking !== 'dismiss' : status === 'pending' || (status === 'needed' && note === undefined)
  const alert = message || note

  async function refresh() {
    const trip = await getTrip()
    if (!isOpenTrip(trip)) return
    onTrip(trip)
    return trip.weather?.watches.find(w => w.item_id === watch.item_id)?.recommend
  }

  async function ask(action: WeatherAsk, why?: string) {
    setMessage('')
    if (note || status === 'expired') {
      // 실패했거나 상황이 바뀐 뒤에는 여행부터 다시 읽는다(여행 버전이 낡으면 서버가 계속 거절한다)
      setWorking(true)
      try {
        const latest = await refresh()
        if (latest?.key !== key || latest.status !== status) return
      } catch {
        return setMessage('여행을 다시 읽지 못했어요. 잠시 뒤 다시 시도해 주세요.')
      } finally {
        setWorking(false)
      }
    }
    await weather.recommend(watch, action, why)
  }

  async function apply(cardId: string) {
    setWorking(true)
    setMessage('')
    try {
      const res = await confirmCard(cardId, true)
      if (!res.held) return void (isOpenTrip(res.trip) && onTrip(res.trip)) // 그새 다른 여행을 열었으면 덮지 않는다
      setMessage(res.reply ?? '상황이 바뀌어 반영하지 않았어요.')
      await refresh()
    } catch (e) {
      setMessage(e instanceof ApiError && e.status < 500 ? e.message : '처리 결과를 확인하지 못했어요.')
      await refresh().catch(() => undefined) // 서버는 처리했을 수 있어 지금 상태를 다시 읽는다
    } finally {
      setWorking(false)
    }
  }

  const again = !loading && (status === 'expired' || status === 'needed')
  if (!loading && !card && !again && !message) return null
  return (
    <div className="mt-3" role="group" aria-label="루티의 날씨 대응 추천" aria-live="polite" aria-busy={loading || working}>
      {loading ? (
        <p className="flex items-center gap-2 text-sm"><LoaderCircle size={16} className="shrink-0 animate-spin" aria-hidden />
          루티가 다른 시간과 실내 장소를 비교하고 있어요.</p>
      ) : card ? <>
        {SELECTION[card.selection] && <Badge tone={card.selection === 'safety' ? 'warn' : 'ok'}>{SELECTION[card.selection]}</Badge>}
        <h2 className="mt-2">{card.title}</h2>
        {card.reasons[0] && <p className="mt-1 text-sm">{card.reasons[0]}</p>}
        {card.warnings[0] && <p className="mt-1 text-sm text-sub">{card.warnings[0]}</p>}
        {card.place && <a className="link inline-flex items-center" href={card.place.url} target="_blank" rel="noreferrer">{card.place.name} 지도에서 보기</a>}
        <div className="mt-3 flex flex-wrap gap-2">
          {card.can_apply && <button type="button" disabled={off} onClick={() => void apply(card.card_id)}
            className="min-h-11 w-full rounded-xl bg-primary px-3 text-white disabled:opacity-45">{card.apply_label}</button>}
          {card.can_retry && <button type="button" disabled={off} aria-expanded={retrying === card.card_id} className={button}
            onClick={() => { setRetrying(retrying === card.card_id ? '' : card.card_id); setFeedback('') }}>다른 걸로</button>}
          <button type="button" disabled={off} className={button} onClick={() => void ask('dismiss')}>
            {card.can_apply ? '그대로 둘게요' : '알겠어요'}</button>
        </div>
        {card.can_retry && retrying === card.card_id && (
          <form className="mt-3" onSubmit={e => { e.preventDefault(); void ask('retry', feedback.trim() || undefined) }}>
            <label className="block text-sm">어떤 점이 아쉬웠나요? (선택)
              <input value={feedback} onChange={e => setFeedback(e.target.value)} maxLength={200} placeholder="예: 박물관은 별로야"
                className="mt-1 min-h-11 w-full rounded-xl border border-field bg-white px-3 text-base" />
            </label>
            <button type="submit" disabled={off} className={button + ' mt-2 w-full'}>다시 고르기</button>
          </form>
        )}
      </> : again && <>
        <p className="text-sm">{status === 'expired' ? '제안한 지 시간이 지났거나 상황이 바뀌었어요.' : '추천을 아직 받지 못했어요.'}</p>
        <button type="button" disabled={off} className={button + ' mt-3 w-full'} onClick={() => void ask('initial')}>다시 확인하기</button>
      </>}
      {!loading && alert && <p role="alert" className="mt-2 text-sm text-warn">{alert}</p>}
    </div>
  )
}
