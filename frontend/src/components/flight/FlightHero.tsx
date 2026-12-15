import { JejuArt } from '../../assets/JejuArt'
import { duration, hhmm, minutesBetween, type TripView } from '../../services/tripView'
import { airport } from '../common/labels'
import { Badge } from '../common/ui'

/** 목업의 노을 카드: 항공편, 원래 도착 → 바뀐 도착, 지연 시간 */
export function FlightHero({ v }: { v: TripView }) {
  const f = v.flight
  if (!f?.arrive) return null
  const now = v.arrival ?? f.arrive
  const diff = minutesBetween(f.arrive, now)
  const tone = v.openRisks.length ? 'warn' : 'neutral'
  return (
    <div className="relative mt-[19px] h-[200px] overflow-hidden rounded-3xl bg-hero p-[19px]">
      <JejuArt className="absolute inset-0 size-full" />
      <div className="relative text-sm font-bold">
        {airport(f.location)} 도착　·　{f.flight}
        <div className="my-1.5 text-[36px] leading-tight font-bold tracking-[-1.6px] tabular-nums">
          {diff !== 0 && <><s className="text-[21px] font-normal text-hero-old">{hhmm(f.arrive, v.tz)}</s> → </>}
          {hhmm(now, v.tz)}
        </div>
        {diff > 0 && <Badge tone={tone}>도착 {duration(diff)} 지연</Badge>}
        {diff < 0 && <Badge tone="ok">도착 {duration(diff)} 빨라짐</Badge>}
        {diff === 0 && <Badge tone="ok">예정대로 도착</Badge>}
      </div>
    </div>
  )
}
