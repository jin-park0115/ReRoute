// 기록 재생 상태: 어떤 기록의 몇 번째 이벤트까지 처리했는지. 화면 데이터는 tripView가 만든다.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { actOnServer, API_URL, getTrip, mergeTrip, processOnServer, resetTrip, serverAhead, serverDiffers } from '../services/api'
import { useWeather } from './useWeather'
import { personal } from '../services/session'
import { firstRun, loadAll, loadRun } from '../services/records'
import { deriveView, nextEvent, servedApproval, userActions, type UserAction } from '../services/tripView'
import type { RecordIndex, Run, RunLogLine, ServerTrip, TripEvent } from '../types/records'

type Load =
  | { status: 'loading' }
  | { status: 'error' }
  | { status: 'ready'; index: RecordIndex; runs: Record<string, Run>; failed: Record<string, string> }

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
  const linked = useRef(false) // 화면이 서버의 지금 상태(챗봇이 바꾼 것 포함)를 보여 주는 중
  const early = useRef<ServerTrip | null>(null) // 서버가 아직 받지 않은 시연 소식까지 미리 처리한 여행. 화면이 따라잡으면 합친다
  const restart = useRef(false) // 화면만 처음부터 돌려서, 챗봇을 열 때 서버도 초기화해야 함
  /** 서버에 저장된 여행이 이 시연과 달라 화면은 기록만 따라간다. 값은 그때까지 루티와 바꾼 일정 수 */
  const [apart, setApart] = useState<number | null>(null)
  const [connectionError, setConnectionError] = useState('')
  const [personalTrip, setPersonalTrip] = useState<ServerTrip | null>(null)
  const weather = useWeather()
  const { syncWeather } = weather
  const timer = useRef<number>(undefined)

  const start = useCallback((id: string, runs: Record<string, Run>, at?: number) => {
    window.clearTimeout(timer.current)
    setBusy(null)
    setArrival(null)
    setServed(null)
    setPersonalTrip(null)
    syncWeather()
    setConnectionError('')
    linked.current = false
    setApart(null)
    early.current = null
    setRunId(id)
    setPos(Math.min(at ?? (demo ? 0 : 1), runs[id]?.record.steps.length ?? 0))
    setSession((s) => s + 1)
  }, [demo, syncWeather])

  const fetchAll = useCallback(() => {
    setLoad({ status: 'loading' })
    loadAll()
      .then((d) => {
        const id = firstRun(d.index, d.runs, demo)
        if (!id) return setLoad({ status: 'error' })
        setLoad({ status: 'ready', ...d })
        start(id, d.runs)
      })
      .catch(() => setLoad({ status: 'error' }))
  }, [start, demo])

  /** 못 읽은 장면 하나만 다시 읽는다. 지금 보고 있는 장면은 그대로 */
  const retryRun = useCallback((id: string) => {
    if (load.status !== 'ready') return
    const entry = load.index.scenarios.find((s) => s.id === id)
    if (!entry) return
    loadRun(entry).then(
      (got) => setLoad((l) => {
        if (l.status !== 'ready') return l
        const { [id]: _, ...failed } = l.failed
        return { ...l, runs: { ...l.runs, [id]: got }, failed }
      }),
      (e) => setLoad((l) => (l.status === 'ready' ? { ...l, failed: { ...l.failed, [id]: e instanceof Error ? e.message : String(e) } } : l)),
    )
  }, [load])

  useEffect(() => {
    fetchAll()
    return () => window.clearTimeout(timer.current)
  }, [fetchAll])

  const runs = useMemo(() => (load.status === 'ready' ? load.runs : {}), [load])
  const run = (served?.entry.id === runId ? served : runs[runId]) as Run | undefined
  const view = useMemo(() => (run && load.status === 'ready' ? deriveView(run, pos, load.index.trip) : null), [run, pos, load])
  const next = run ? nextEvent(run, pos) : undefined
  const actions = useMemo(() => !run?.record.steps.length ? []
    : run.record.scenario_id === 'custom' ? servedApproval(runId, run, view?.offer?.proposal)
      : userActions(runs, runId, pos), [runs, runId, pos, run, view])

  /** 기록의 다음 이벤트를 처리한다. 사용자 행동이면 그 행동이 있는 기록(id)으로 이어 간다 */
  const advance = useCallback((id = runId, from?: Run) => {
    const target = from ?? (id === runId ? run : runs[id])
    const step = target?.record.steps[pos]
    if (!step || busy) return
    const log = target.log.find((l) => l.event_id === step.after_event)
    // 서버가 처리한 결과는 이미 기다렸으니 바로 보여 준다
    const kind: BusyKind | null = from ? null : step.event.type === 'user_approved' ? 'rechecking' : log?.llm_calls ? 'analyzing' : null
    const finish = () => {
      linked.current = false // 서버는 기록으로 받은 소식을 모른다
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

  /** 챗봇이 바꾼 서버 상태를 모든 화면에 반영한다. 못 하면(다른 여행·서버가 화면보다 뒤) false.
   *  starting: 시연의 첫 소식을 막 받음. 전에 승인하거나 고친 여행이 저장돼 있으면 시연을 덮지 않는다 */
  const sync = useCallback((trip: ServerTrip, starting = false) => {
    early.current = null
    const edits = trip.schedule_log.length
    if (demo && runs[runId] && trip.scenario_id === runId) {
      if (!pos) { // 소식을 받기 전에 루티를 열어도 시연을 앞질러 가지 않는다
        setPersonalTrip(trip)
        return !edits
      }
      if (apart !== null || serverDiffers(runs[runId], trip) || (starting && !serverAhead(runs[runId], pos, trip) && (edits || trip.steps.length !== pos))) {
        linked.current = false
        setApart(old => old ?? edits)
        setPersonalTrip(trip)
        return edits === (apart ?? edits)
      }
    }
    if (demo && serverAhead(runs[runId], pos, trip)) {
      // 소식을 하나씩 받는 시연이라 화면은 그대로 두고, 승인·거절만 서버로 이어 준다
      early.current = trip
      linked.current = true
      setPersonalTrip(trip)
      return true
    }
    const serverSchedule = !demo && (!runs[trip.scenario_id] || trip.scenario_id !== runId || !trip.steps.length || pos > trip.steps.length)
    const merged = runs[runId] ? mergeTrip(runs[runId], pos, trip, serverSchedule) : null
    linked.current = !!merged
    syncWeather(trip.weather, !!merged)
    if (trip.instance_id || trip.scenario_id === 'custom') {
      setPersonalTrip(trip)
      setConnectionError('')
    }
    if (!merged) return false
    setServed(merged.run)
    setPos(merged.pos)
    return true
  }, [runs, runId, pos, demo, apart, syncWeather])

  useEffect(() => { if (early.current && pos > 0 && !busy) sync(early.current) }, [pos, busy, sync])

  /** 사용자 행동. 서버가 있으면 승인·거절을 서버가 처리하고, 안 되면(꺼짐·다른 상태·없는 행동) 기록으로 이어 간다 */
  const act = useCallback((a: UserAction) => {
    if (apart !== null) return advance(a.runId)
    if (personal && (a.event.type === 'user_approved' || a.event.type === 'user_rejected')) {
      const proposal = view?.offer?.proposal
      if (busy) return
      if (!proposal || !personalTrip || !linked.current) {
        setConnectionError('여행을 다시 열고 최신 제안을 확인해 주세요.')
        return
      }
      setBusy('rechecking')
      setConnectionError('')
      actOnServer({ ...a.event, proposal_ref: proposal.proposal_id }).then((trip) => {
        if (!sync(trip)) throw new Error()
        const step = trip.steps.at(-1)!
        if (step.decision === 'hold') setConnectionError(step.reason)
        else setArrival((x) => ({ event: a.event, n: (x?.n ?? 0) + 1, by: 'server' }))
      }).catch(() => setConnectionError('처리 결과를 확인하지 못했어요. 여행을 다시 열어 확인해 주세요.'))
        .finally(() => setBusy(null))
      return
    }
    const target = runs[a.runId]
    if (!API_URL || !target || busy || (a.event.type !== 'user_approved' && a.event.type !== 'user_rejected')) return advance(a.runId)
    setBusy('rechecking')
    if (linked.current) {
      actOnServer(a.event).then(
        (trip) => {
          setBusy(null)
          if (!sync(trip)) return advance(a.runId)
          const s = trip.steps.at(-1)!
          const base = runs[runId].log[0]
          setArrival((x) => ({
            log: { ...base, event_id: s.after_event, decision: s.decision, reason: s.reason, llm_calls: s.llm_calls },
            event: a.event, n: (x?.n ?? 0) + 1, by: 'server',
          }))
        },
        () => {
          setBusy(null)
          if (a.event.event_id !== 'TASTE-REJECT') advance(a.runId) // 기록에 없는 선택은 기록으로 이어 갈 수 없다
        },
      )
      return
    }
    processOnServer(target, pos, a.event).then(
      (next) => {
        restart.current = false
        setServed(next)
        setBusy(null)
        advance(a.runId, next) // 누르기 전의 advance: 그때 busy가 없었으니 막히지 않는다
      },
      () => {
        setBusy(null)
        advance(a.runId)
      },
    )
  }, [runs, runId, pos, busy, advance, sync, view, personalTrip, apart])

  /** 챗봇 화면을 열 때: 서버의 여행과 대화를 읽는다. 화면을 처음부터 돌렸거나 다른 여행이면 서버도 처음부터 */
  const custom = run?.record.scenario_id === 'custom'
  const openChat = useCallback(async () => {
    if (!demo || custom) return getTrip()
    const id = runs[runId].record.scenario_id
    let trip = restart.current ? null : await getTrip(id)
    if (trip?.scenario_id !== id) trip = await resetTrip(id)
    restart.current = false
    return trip!
  }, [demo, custom, runs, runId])

  // 기존 시연은 화면에서 소식을 받은 뒤에만 동기화한다. 개인화 모드는 처음 열 때도 복원한다.
  const ready = pos > 0 && runId === runs[runId]?.record.scenario_id
  useEffect(() => {
    if (!personal || !ready) return
    let live = true
    openChat().then((trip) => {
      if (!live) return
      sync(trip, true)
      setConnectionError('')
    }, () => {
      if (live) setConnectionError('저장된 여행을 불러오지 못했어요. 아래는 예제 기록이에요.')
    })
    return () => { live = false }
  // 같은 여행에서 한 단계 진행할 때마다 서버를 초기화하지 않는다.
  }, [session, ready, runId, openChat])

  return {
    personalTrip, connectionError, weather, apart: apart !== null,
    load, runs, run, runId, pos, view, next, actions, busy, arrival, session,
    retry: fetchAll, retryRun,
    resetAfterChat: () => { restart.current = false; start(runId, runs) },
    reset: () => { restart.current = true; start(runId, runs) },
    select: (id: string, at?: number) => { restart.current = !personal; start(id, runs, at) },
    advance, act, openChat, sync,
  }
}

export type Replay = ReturnType<typeof useReplay>
