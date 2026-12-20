// 데이터 접근 계층: 화면은 이 파일만 거쳐 기록을 읽는다. API가 생기면 이 파일만 바꾼다.
import type { BookingRecord, RecordIndex, Run, RunLogLine, ScenarioEntry, StateRecord } from '../types/records'
import { API_URL, getBookings } from './api'
import { personal } from './session'

const BASE = `${import.meta.env.BASE_URL}records/`

async function get(path: string): Promise<Response> {
  const res = await fetch(BASE + path, { cache: 'no-store' })
  if (!res.ok) throw new Error(`${path}: ${res.status}`)
  return res
}

export function parseLog(text: string): RunLogLine[] {
  return text.split('\n').filter((l) => l.trim()).map((l) => JSON.parse(l) as RunLogLine)
}

export async function loadRun(entry: ScenarioEntry): Promise<Run> {
  const [state, log] = await Promise.all([get(entry.state), get(entry.log)])
  try {
    return { entry, record: (await state.json()) as StateRecord, log: parseLog(await log.text()) }
  } catch {
    throw new Error(`${entry.id}: 기록 형식 오류`) // 파서 원문은 화면에 보이지 않게
  }
}

/** 예제 하나를 못 읽어도 나머지는 연다(#271). failed: 장면 ID → 사유. 목록(index.json)을 못 읽으면 실패 */
export async function loadAll(): Promise<{ index: RecordIndex; runs: Record<string, Run>; failed: Record<string, string> }> {
  const index = (await (await get('index.json')).json()) as RecordIndex
  const got = await Promise.allSettled(index.scenarios.map(loadRun))
  const runs: Record<string, Run> = {}
  const failed: Record<string, string> = {}
  got.forEach((g, i) => {
    if (g.status === 'fulfilled') runs[g.value.entry.id] = g.value
    else failed[index.scenarios[i].id] = g.reason instanceof Error ? g.reason.message : String(g.reason)
  })
  return { index, runs, failed }
}

/** 처음 열 장면. 일반 여행은 첫 장면(자기 여행)만: 못 읽었으면 다른 예제로 바꾸지 않고 없음.
 *  시연은 읽은 장면 중 첫 번째 */
export function firstRun(index: RecordIndex, runs: Record<string, Run>, demo: boolean): string | undefined {
  const head = index.scenarios[0]?.id
  return demo ? index.scenarios.find((s) => runs[s.id])?.id : head && runs[head] ? head : undefined
}

/** 서버가 있으면 서버가 고른 예약(시연 Gmail 또는 예제 메일)을, 없으면 정적 기록을 쓴다.
 *  개인 여행 조회 실패 시 예제 카드로 바꾸지 않는다. */
export async function loadBookings(): Promise<BookingRecord & { picked?: string[] }> {
  if (personal || API_URL) return getBookings()
  return (await (await get('bookings.json')).json()) as BookingRecord
}
