import { Circle, CircleCheck, Plane } from 'lucide-react'
import type { Alternative, Item } from '../../types/records'
import { altCost, hhmm } from '../../services/tripView'
import { Badge } from '../common/ui'

type Props = {
  option: Alternative
  tz: string
  items: Item[]
  required: string[]
  selected: boolean
  recommended: boolean
  pending: boolean
  select: () => void
}

/** 비교 결과와 일정 분류는 기록에서 가져온다. 공항 도착과 숙소 직행 시각을 구분한다. */
export function FlightChoice({ option: a, tz, items, required, selected, recommended, pending, select }: Props) {
  const names = (ids?: string[]) => ids?.map((id) => items.find((i) => i.id === id)?.name ?? id).join(', ')
  const must = names(a.unconfirmed?.filter((id) => required.includes(id)))
  const other = names(a.unconfirmed?.filter((id) => !required.includes(id)))
  return (
    <button type="button" aria-pressed={selected} disabled={!pending && !selected} onClick={select}
      className={`mt-3 w-full rounded-[18px] border-2 p-4 text-left ${selected ? 'border-chosen bg-chosen-bg' : 'border-choice'} disabled:opacity-60`}>
      <span className="flex items-center justify-between">
        <span className="flex items-center gap-2">
          {selected ? <CircleCheck className="text-chosen" size={20} aria-hidden /> : <Circle size={20} aria-hidden />}
          {a.flight}
        </span>
        {recommended && <Badge tone="ok">추천</Badge>}
      </span>
      {a.depart && a.airport_arrive && (
        <span className="mt-3 flex items-center justify-between gap-2 text-[20px] tabular-nums">
          <span>{hhmm(a.depart, tz)} <small className="text-sm">출발</small></span>
          <Plane size={18} className="text-icon" aria-hidden />
          <span>{hhmm(a.airport_arrive, tz)} <small className="text-sm">공항 도착</small></span>
        </span>
      )}
      <span className="mt-1 block text-sm font-normal text-sub">택시로 바로 가면 {hhmm(a.arrive, tz)} 숙소 도착</span>
      <span className="mt-2 block text-sm tabular-nums">{altCost(a)}</span>
      <span className="mt-3 grid gap-1 border-t border-field pt-3 text-sm font-normal">
        {!!a.kept?.length && <span>그대로 갈 수 있어요 · {names(a.kept)}</span>}
        {!!a.at_risk?.length && <span className="text-warn">늦을 수 있어요 · {names(a.at_risk)}</span>}
        {must && <span className="font-semibold"><Badge tone="warn">꼭 지킬 일정 확인 필요</Badge> {must}</span>}
        {other && <span>확인 필요 · {other}</span>}
      </span>
    </button>
  )
}
