import { Badge } from '../common/ui'
import type { ReactNode } from 'react'
import japanDay from '../../assets/hero/japan-day.webp'
import japanNight from '../../assets/hero/japan-night.webp'
import jejuDay from '../../assets/hero/jeju-day.webp'
import jejuNight from '../../assets/hero/jeju-night.webp'
import { duration, hhmm, minutesBetween, type TripView } from '../../services/tripView'
import { airport, heroScene } from '../common/labels'

const ART = { jeju: [jejuDay, jejuNight], japan: [japanDay, japanNight] }
type HeroView = Pick<TripView, 'flight' | 'arrival' | 'openRisks' | 'tz'>

/** 여행지 그림을 깐 카드 틀. 홈 캐러셀의 슬라이드도 이 틀을 쓴다 */
export function HeroFrame({ code, at, tz, className = '', children, footer }: {
  code?: string | null; at: string; tz: string; className?: string; children: ReactNode; footer?: ReactNode
}) {
  const { place, night } = heroScene(code, at, tz)
  return (
    <div className={`relative h-[200px] overflow-hidden rounded-3xl bg-hero p-5 ${night ? 'text-white' : ''} ${className}`}>
      <img src={ART[place][+night]} alt="" className="absolute inset-0 size-full object-cover" />
      {/* 글자가 놓이는 왼쪽만 받쳐 준다. 오른쪽 그림은 그대로 보인다 */}
      <div className={`absolute inset-0 bg-linear-to-r to-transparent to-85% ${night ? 'from-black/60' : 'from-white/90'}`} />
      <div className="relative">{children}</div>
      {footer && <div className="absolute inset-x-3 bottom-3">{footer}</div>}
    </div>
  )
}

/** 항공편의 예약 시각과 최신 도착 시각. note: 아직 새 소식을 확인하지 못해 예약 시각만 보여 줄 때의 안내 */
export function FlightHeroBody({ v, scheduledLabel = '예정대로 도착', note }: { v: HeroView; scheduledLabel?: string; note?: string }) {
  const f = v.flight!
  const now = v.arrival ?? f.arrive!
  const diff = minutesBetween(f.arrive!, now)
  const { night } = heroScene(f.location, now, v.tz)
  return (
    <div className="text-sm font-bold">
      {airport(f.location)} 도착　·　{f.flight}
      <div className="my-1.5 text-[36px] leading-tight font-bold tracking-[-0.04em] tabular-nums">
        {diff !== 0 && <><s className={`text-[21px] font-normal ${night ? 'text-white/60' : 'text-hero-old'}`}>{hhmm(f.arrive!, v.tz)}</s> → </>}
        {hhmm(now, v.tz)}
      </div>
      {note ? <Badge tone="neutral">{note}</Badge>
        : diff > 0 ? <Badge tone="warn">{duration(diff)} 늦어졌어요</Badge>
        : diff < 0 ? <Badge tone="ok">{duration(-diff)} 빨라졌어요</Badge>
        : f.vendor_status ? <Badge tone={f.vendor_status === 'confirmed' ? 'ok' : 'warn'}>
          {f.vendor_status === 'confirmed' ? '항공사 확인 완료' : f.vendor_status === 'waiting' ? '항공권 변경이 필요해요' : '항공권을 다시 확인해 주세요'}
        </Badge> : <Badge tone="ok">{scheduledLabel}</Badge>}
    </div>
  )
}

/** 항공편의 예약 시각과 최신 도착 시각을 같은 카드에 표시한다. */
export function FlightHero({ v, scheduledLabel }: { v: HeroView; scheduledLabel?: string }) {
  const f = v.flight
  if (!f?.arrive) return null
  return (
    <HeroFrame code={f.location} at={v.arrival ?? f.arrive} tz={v.tz} className="mt-[19px]">
      <FlightHeroBody v={v} scheduledLabel={scheduledLabel} />
    </HeroFrame>
  )
}
