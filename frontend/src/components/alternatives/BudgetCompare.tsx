import { plainAlternative } from '../../services/plainText'
import type { Replay } from '../../hooks/useReplay'
import { altArrival, altCost, altName, budgetVariants, deriveView, won, type Trip } from '../../services/tripView'

/** 같은 도착 변경에서 예산만 바꾼 기록이 있으면 추천 결과를 나란히 보여 준다. 기록이 없으면 그리지 않는다 */
export function BudgetCompare({ r, trip }: { r: Replay; trip: Trip }) {
  const variants = budgetVariants(r.runs, r.runId)
  // 기록은 기본 취향으로 계산한 것이라, 취향으로 다시 계산한 추천과 나란히 두지 않는다(#167)
  if (!r.run || !variants.length || r.run.record.steps.some((s) => s.personalized)) return null
  const cols = [r.run, ...variants]
    .sort((a, b) => (b.record.budget ?? 0) - (a.record.budget ?? 0))
    .map((run) => ({ budget: run.record.budget ?? 0, v: deriveView(run, 1, trip) }))
  return (
    <section>
      <h2>예산에 따라 달라지는 추천</h2>
      <div className="grid grid-cols-2 gap-2.5">
        {cols.map(({ budget, v }) => {
          const rec = v.offer?.alternatives.find((a) => a.id === v.offer?.recommended)
          const out = v.offer?.alternatives.filter((a) => !a.pass && a.reason.includes('예산')) ?? []
          return (
            <div key={budget} className="rounded-[20px] bg-surface p-4">
              <small className="text-[13px] text-sub">{won(budget)}까지 더 쓰면</small>
              {rec ? (
                <>
                  <b className="mt-1 block">{altName(trip, rec)}</b>
                  <p className="text-sm tabular-nums">{altCost(rec)} · {altArrival(rec, v.tz)}</p>
                </>
              ) : <b className="mt-1 block">추천 없음</b>}
              {out.map((a) => <small key={a.id} className="mt-1.5 block text-xs text-sub">{altName(trip, a)} · {plainAlternative(a.reason)}</small>)}
            </div>
          )
        })}
      </div>
    </section>
  )
}
