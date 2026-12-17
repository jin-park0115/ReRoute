// 실제 기록(public/records)으로 홈 알림을 확인한다. 서버 tests/test_alerts.py와 같은 결과여야 한다.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, it } from 'vitest'
import type { Item, RecordIndex, Run, StateRecord } from '../types/records'
import { deriveAlerts, itemLabel, nextItem, openAlerts } from './alerts'
import { parseLog } from './records'

const DIR = fileURLToPath(new URL('../../public/records', import.meta.url))
const read = (f: string) => readFileSync(join(DIR, f), 'utf-8')
const index = JSON.parse(read('index.json')) as RecordIndex
const runs: Record<string, Run> = Object.fromEntries(index.scenarios.map((e) => [e.id, {
  entry: e, record: JSON.parse(read(e.state)) as StateRecord, log: parseLog(read(e.log)),
}]))
const brief = (id: string, pos = runs[id].record.steps.length) =>
  deriveAlerts(runs[id], pos, index.trip.tz).map((a) => [a.kind, a.status, a.cleared_by])

it('변경 소식이 오면 알림을 열고 대안을 고르면 닫는다', () => {
  expect(brief('S1', 0)).toEqual([])
  const [open] = deriveAlerts(runs.S1, 1, index.trip.tz)
  expect([open.title, open.detail, open.cta]).toEqual(['일정 2건을 조정해야 해요', 'KE1207 150분 지연 · 도착 18:00 → 20:30', 'alternatives'])
  expect(brief('S1')).toEqual([['risk', 'cleared', 'approved']])
  expect(brief('S5')).toEqual([['risk', 'cleared', 'rejected']])
})

it('정정·질문·업체 거절도 서버와 같은 규칙으로 열고 닫는다', () => {
  expect(brief('S4')).toEqual([['risk', 'cleared', 'withdrawn']])
  expect(brief('S3')).toEqual([['question', 'cleared', 'answered']])
  expect(brief('E14')).toEqual([['risk', 'cleared', 'approved'], ['unresolved', 'open', null]])
  expect(brief('S2')).toEqual([['risk', 'open', null]]) // 같은 소식이 또 와도 한 장
  expect(openAlerts(deriveAlerts(runs.E14, 3, index.trip.tz)).map((a) => a.kind)).toEqual(['unresolved'])
})

it('알림이 없으면 지금 이후 가장 가까운 일정을 고른다', () => {
  const items = runs.S1.record.initial.items as Item[]
  const now = '2027-05-24T14:00:00+09:00'
  const first = nextItem(items, now)!
  expect([first.item.type, itemLabel(first.item)]).toEqual(['flight', 'KE1207 도착'])
  // 지연된 도착 시각을 쓰고, 조정 중인 렌터카는 건너뛴다
  const later = nextItem(items, now, '2027-05-24T20:30:00+09:00', ['CAR-1'])!
  expect([later.item.type, later.at]).toEqual(['flight', '2027-05-24T20:30:00+09:00'])
  expect(nextItem(items, '2030-01-01T00:00:00+09:00')).toBeUndefined()
})
