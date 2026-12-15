// 기록 재생 상태: 어떤 기록의 몇 번째 이벤트까지 처리했는지. 화면 데이터는 tripView가 만든다.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { API_URL, processOnServer } from '../services/api'
import { loadAll } from '../services/records'
import { deriveView, nextEvent, userActions, type UserAction } from '../services/tripView'
import type { RecordIndex, Run, RunLogLine, TripEvent } from '../types/records'

type Load =
  | { status: 'loading' }
  | { status: 'error' }
  | { status: 'ready'; index: RecordIndex; runs: Record<string, Run> }

export type BusyKind = 'analyzing' | 'rechecking'
/** server: 승인·거절을 서버가 처리함, record: 기록 재생 */
export interface Arrival { log?: RunLogLine; event: TripEvent; n: number; by: 'server' | 'record' }

// 기록 재생이라 실제 처리 시간은 없다. 영상에서 "분석 중"·"재확인 중" 단계가 보이도록 잠깐 보여 준다
const DELAY: Record<BusyKind, number> = { analyzing: 1200, rechecking: 800 }

/** demo: 처음 이벤트 전부터 시작(시연 패널로 이벤트를 받음). 일반 화면은 첫 이벤트를 처리한 상태로 연다 */
export function useReplay(demo: boolean) {
  const [load, setLoad] = useState<Load>({ status: 'loading' })
  const [runId, setRunId] = useState('')
  const [pos, setPos] = useState(0)
  const [busy, setBusy] = useState<BusyKind | null>(null)
  const [arrival, setArrival] = useState<Arrival | null>(null)
  const [session, setSession] = useState(0) // 바뀌면 초안 편집·대안 선택 같은 화면 상태도 비운다
  const [served, setServed] = useState<Run | null>(null) // 서버가 처리한 단계로 바꾼 기록(#125). 기록을 바꾸면 비운다
  const timer = useRef<number>(undefined)

  const start = useCallback((id: string, runs: Record<string, Run>, at?: number) => {
    window.clearTimeout(timer.current)
    setBusy(null)
    setArrival(null)
    setServed(null)
    setRunId(id)
    setPos(Math.min(at ?? (demo ? 0 : 1), runs[id]?.record.steps.length ?? 0))
    setSession((s) => s + 1)
  }, [demo])

  const fetchAll = useCallback(() => {
    setLoad({ status: 'loading' })
    loadAll()
      .then((d) => {
        setLoad({ status: 'ready', ...d })
        start(d.index.scenarios[0]?.id ?? '', d.runs)
      })
      .catch(() => setLoad({ status: 'error' }))
  }, [start])

  useEffect(() => {
    fetchAll()
    return () => window.clearTimeout(timer.current)
  }, [fetchAll])

  const runs = useMemo(() => (load.status === 'ready' ? load.runs : {}), [load])
  const run = (served?.entry.id === runId ? served : runs[runId]) as Run | undefined
  const view = useMemo(() => (run && load.status === 'ready' ? deriveView(run, pos, load.index.trip) : null), [run, pos, load])
  const next = run ? nextEvent(run, pos) : undefined
  const actions = useMemo(() => userActions(runs, runId, pos), [runs, runId, pos])

  /** 기록의 다음 이벤트를 처리한다. 사용자 행동이면 그 행동이 있는 기록(id)으로 이어 간다 */
  const advance = useCallback((id = runId, from?: Run) => {
    const target = from ?? (id === runId ? run : runs[id])
    const step = target?.record.steps[pos]
    if (!step || busy) return
    const log = target.log.find((l) => l.event_id === step.after_event)
    // 서버가 처리한 결과는 이미 기다렸으니 바로 보여 준다
    const kind: BusyKind | null = from ? null : step.event.type === 'user_approved' ? 'rechecking' : log?.llm_calls ? 'analyzing' : null
    const finish = () => {
      setRunId(id)
      setPos(pos + 1)
      setBusy(null)
      setArrival((a) => ({ log, event: step.event, n: (a?.n ?? 0) + 1, by: from ? 'server' : 'record' }))
    }
    if (kind) {
      setBusy(kind)
      timer.current = window.setTimeout(finish, DELAY[kind])
    } else finish()
  }, [runs, run, runId, pos, busy])

  /** 사용자 행동. 서버가 있으면 승인·거절을 서버가 처리하고, 안 되면(꺼짐·다른 상태·없는 행동) 기록으로 이어 간다 */
  const act = useCallback((a: UserAction) => {
    const target = runs[a.runId]
    if (!API_URL || !target || busy || (a.event.type !== 'user_approved' && a.event.type !== 'user_rejected')) return advance(a.runId)
    setBusy('rechecking')
    processOnServer(target, pos, a.event).then(
      (next) => {
        setServed(next)
        setBusy(null)
        advance(a.runId, next) // 누르기 전의 advance: 그때 busy가 없었으니 막히지 않는다
      },
      () => {
        setBusy(null)
        advance(a.runId)
      },
    )
  }, [runs, pos, busy, advance])

  return {
    load, runs, run, runId, pos, view, next, actions, busy, arrival, session,
    retry: fetchAll,
    reset: () => start(runId, runs),
    select: (id: string, at?: number) => start(id, runs, at),
    advance, act,
  }
}

export type Replay = ReturnType<typeof useReplay>
