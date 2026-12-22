// 실제 기록(public/records)으로 홈 알림을 확인한다. 서버 tests/test_alerts.py와 같은 결과여야 한다.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, it } from 'vitest'
import type { Item, RecordIndex, Run, StateRecord } from '../types/records'
import { deriveAlerts, itemLabel, missedItems, nextItem, openAlerts } from './alerts'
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
  expect([open.title, open.detail, open.cta]).toEqual(['일정 2건을 조정해야 해요', 'KE1207 2시간 30분 지연 · 도착 18:00 → 20:30', 'alternatives'])
  expect(brief('S1')).toEqual([['risk', 'cleared', 'approved']])
  expect(brief('S5')).toEqual([['risk', 'cleared', 'rejected']])
})

it('지연이 줄어든 소식도 예약한 도착과 비교해 알린다', () => {
  const run = structuredClone(runs.S1)
  run.record.steps[0].event.before = '2027-05-24T22:30:00+09:00'
  expect(deriveAlerts(run, 1, index.trip.tz)[0].detail).toBe('KE1207 2시간 30분 지연 · 도착 18:00 → 20:30')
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
  const later = nextItem(items, now, { 'FLT-1': '2027-05-24T20:30:00+09:00' }, ['CAR-1'])!
  expect([later.item.type, later.at]).toEqual(['flight', '2027-05-24T20:30:00+09:00'])
  expect(nextItem(items, '2030-01-01T00:00:00+09:00')).toBeUndefined()
})

it('위험 계산이 보류돼도 새 도착 전에 지나는 일정은 다음 일정으로 고르지 않는다', () => {
  const day = (d: number, t: string) => `2027-01-${d}T${t}:00+09:00`
  const items = [
    { id: 'OUT', type: 'flight', status: 'booked', flight: 'RR901', arrive: day(15, '10:40') },
    { id: 'CAR-1', type: 'rental', status: 'booked', pickup_at: day(15, '11:40') },
    { id: 'HTL-1', type: 'hotel', status: 'booked', checkin_until: day(15, '22:00') },
    { id: 'USR-1', type: 'appointment', status: 'booked', at: day(16, '12:00') },
    { id: 'BACK', type: 'flight', status: 'booked', flight: 'RR902', arrive: day(17, '18:00') },
  ] as Item[]
  const next = (now: string, arrivals: Record<string, string>, list = items) => nextItem(list, now, arrivals, Object.keys(missedItems(list, arrivals)))
  const before = '2026-12-22T10:00:00+09:00'
  expect(next(before, { OUT: day(15, '20:40') })).toMatchObject({ item: { id: 'OUT' }, at: day(15, '20:40') })
  expect(missedItems(items, { OUT: day(15, '20:40') })).toEqual({ 'CAR-1': day(15, '20:40') })
  // 새 도착 뒤에도 지나간 픽업으로 되돌아가지 않는다
  expect(next(day(15, '20:50'), { OUT: day(15, '20:40') })?.item.id).toBe('HTL-1')
  // 업체가 확정한 시각이라도 도착 전이면 건너뛰고, 도착 뒤로 정한 픽업은 고른다
  const moved = (at: string) => items.map((i) => i.id === 'CAR-1' ? { ...i, status: 'rescheduled' as const, pickup_at: at } : i)
  expect(next(before, { OUT: day(15, '20:40') }, moved(day(15, '14:30')))?.item.id).toBe('OUT')
  expect(next(day(15, '20:45'), { OUT: day(15, '20:40') }, moved(day(15, '21:30')))?.item.id).toBe('CAR-1')
  // 앞당겨진 도착은 그대로 둔다
  expect(next(day(15, '11:00'), { OUT: day(15, '10:20') })?.item.id).toBe('CAR-1')
  // 오는 편 지연은 여행 중 일정을 빼지 않고, 오는 편만 새 시각이다
  expect(next(day(16, '09:00'), { BACK: day(17, '20:00') })?.item.id).toBe('USR-1')
  expect(next(before, { BACK: day(17, '20:00') })).toMatchObject({ item: { id: 'OUT' }, at: day(15, '10:40') })
  expect(next(day(17, '09:00'), { OUT: day(15, '20:40'), BACK: day(17, '20:00') })).toMatchObject({ item: { id: 'BACK' }, at: day(17, '20:00') })
})
