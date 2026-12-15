// 데이터 접근 계층: 화면은 이 파일만 거쳐 기록을 읽는다. API가 생기면 이 파일만 바꾼다.
import type { RecordIndex, Run, RunLogLine, ScenarioEntry, StateRecord } from '../types/records'

const BASE = `${import.meta.env.BASE_URL}records/`

async function get(path: string): Promise<Response> {
  const res = await fetch(BASE + path, { cache: 'no-store' })
  if (!res.ok) throw new Error(`${path}: ${res.status}`)
  return res
}

export function parseLog(text: string): RunLogLine[] {
  return text.split('\n').filter((l) => l.trim()).map((l) => JSON.parse(l) as RunLogLine)
}

async function loadRun(entry: ScenarioEntry): Promise<Run> {
  const [state, log] = await Promise.all([get(entry.state), get(entry.log)])
  return { entry, record: (await state.json()) as StateRecord, log: parseLog(await log.text()) }
}

export async function loadAll(): Promise<{ index: RecordIndex; runs: Record<string, Run> }> {
  const index = (await (await get('index.json')).json()) as RecordIndex
  const runs = await Promise.all(index.scenarios.map(loadRun))
  return { index, runs: Object.fromEntries(runs.map((r) => [r.entry.id, r])) }
}
