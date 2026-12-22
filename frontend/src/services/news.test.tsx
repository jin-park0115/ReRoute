// 루티가 먼저 거는 말: 시연 이벤트와 내 여행 소식. 서버는 부르지 않는다
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { RoutieCall } from '../components/chat/RoutieCall'
import { BottomBar, RoutieNews } from '../components/common/ui'
import type { RecordIndex, Run, ServerTrip, StateRecord } from '../types/records'
import { serverAhead, serverDiffers, type OnboardingTrip, type SlackStatus } from './api'
import { demoNews, newCall, urgentCall } from './news'
import { parseLog } from './records'
import { deriveView } from './tripView'

const DIR = fileURLToPath(new URL('../../public/records', import.meta.url))
const read = (f: string) => readFileSync(join(DIR, f), 'utf-8')
const index = JSON.parse(read('index.json')) as RecordIndex
const load = (id: string): Run => {
  const entry = index.scenarios.find(e => e.id === id)!
  return { entry, record: JSON.parse(read(entry.state)) as StateRecord, log: parseLog(read(entry.log)) }
}
const say = (id: string, pos: number, run = load(id)) => demoNews(run, pos, deriveView(run, pos, index.trip))

describe('시연 이벤트', () => {
  it('받기 전에는 조용하고 지연이 오면 급하게 알린다', () => {
    expect(say('S1', 0)).toBeNull()
    expect(say('S1', 1)).toMatchObject({ urgent: true, say: ['다음 일정에', '늦을 수 있어요!'], to: { page: 'alternatives' } })
  })
  it('승인하면 멈추고 업체가 확인하면 급하지 않게 알린다', () => {
    expect(say('S1', 2)).toBeNull()
    expect(say('S1', 3)).toMatchObject({ urgent: false, say: ['업체가 변경을', '확인했어요!'] })
    expect(say('E14', 3)).toMatchObject({ urgent: true, title: '업체가 아직 답하지 않았어요' })
  })
  it('영향이 없거나 겹치는 소식은 침묵하고, 남은 일은 계속 말한다', () => {
    expect(say('S29', 1)).toBeNull()
    expect(say('S30', 2)).toBeNull()
    expect(say('S2', 3)?.key).toBe(say('S2', 1)?.key)
  })
  it('질문은 답할 때까지, 정정은 새 소식으로 말한다', () => {
    expect(say('S37', 1)).toMatchObject({ urgent: true, ask: 'traveler.checked_bag', lines: ['위탁 수하물이 있으신가요?'] })
    expect(say('S37', 2)).toBeNull()
    expect(say('S4', 2)).toMatchObject({ urgent: false, title: '도착 시각이 정정됐어요' })
  })
  it('날씨와 Slack 소식도 말하고, 확인되지 않은 Slack 단서는 새로 말하지 않는다', () => {
    expect(say('S39', 1)?.say).toEqual(['일정 시간에', '비 예보가 있어요'])
    expect(say('S39', 2)?.say).toEqual(['지금은 이동을', '미루는 게 좋아요'])
    expect(say('S34', 3)?.lines[0]).toBe('친구와 저녁 약속 · 20:45 → 22:40')
    expect(say('S34', 5)?.key).toBe(say('S34', 3)?.key)
    expect(say('S34', 6)?.title).toContain('정해졌어요')
  })
  it('서버가 다음 소식까지 미리 처리했어도 하나씩 받고, 사용자가 한 일은 그대로 이어 간다', () => {
    const at = (id: string, count: number, log: object[] = []) => ({ scenario_id: id, schedule_log: log, steps: load(id).record.steps.slice(0, count) }) as unknown as ServerTrip
    expect(serverAhead(load('S4'), 1, at('S4', 2))).toBe(true)
    expect(serverAhead(load('S4'), 2, at('S4', 2))).toBe(false)
    expect(serverAhead(load('S1'), 1, at('S1', 2))).toBe(false) // 두 번째는 사용자의 승인
    expect(serverAhead(load('S4'), 1, at('S4', 2, [{}]))).toBe(false) // 루티와 일정을 바꿨다
  })
  it('저장된 여행에 이벤트가 없으면 앞서 간 것이 아니다', () => {
    expect(serverAhead(load('S1'), 1, { scenario_id: 'S1', schedule_log: [], steps: [] } as unknown as ServerTrip)).toBe(false)
  })
  it('서버의 판단이 기록과 다르면 시연은 기록을 따라간다', () => {
    const steps = (decision: string) => ({ scenario_id: 'S34', schedule_log: [], steps: [{ ...load('S34').record.steps[0], decision }] }) as unknown as ServerTrip
    expect(serverDiffers(load('S34'), steps('hold'))).toBe(true)
    expect(serverDiffers(load('S34'), steps('intervene'))).toBe(false)
    expect(serverDiffers(load('S34'), { ...steps('hold'), schedule_log: [{}] } as unknown as ServerTrip)).toBe(false)
  })
  it('사용자에게 내부 이름이나 계산식을 보여 주지 않는다', () => {
    for (const { id } of index.scenarios) for (let pos = 1; pos <= load(id).record.steps.length; pos++) {
      const n = say(id, pos)
      if (n) expect([...n.say, n.title, ...n.lines].join(' '), `${id} ${pos}`).not.toMatch(/ALT-|CAR-|APT-|PRP-|EVT-|≥|undefined/)
    }
  })
})

describe('내 여행', () => {
  const trip = (more: object) => ({ instance_id: 'i', chat: [], items: [], ...more }) as unknown as OnboardingTrip
  it('결항·지연은 확인할 때까지 급하게 말한다', () => {
    const t = trip({ gmail_monitor: { notices: [{ flight: 'RR901', cancelled: true }] } })
    expect(urgentCall(t, [])?.say).toEqual(['RR901편이', '결항됐어요!'])
    expect(urgentCall(t, ['mail:RR901:cancelled'])).toBeNull()
    expect(urgentCall({ ...t, expires_at: '2027-01-01' }, [])).toBeNull()
  })
  it('Slack 소식은 루티에서 보기 전까지만 말한다', () => {
    const slack = { notices: [{ title: '저녁', summary: '8시', resolution: null }] } as unknown as SlackStatus
    expect(newCall(trip({}), slack, undefined, [])?.say[0]).toBe('Slack에서')
    expect(newCall(trip({}), slack, undefined, ['slack:저녁8시'])).toBeNull()
  })
  it('루티 탭은 새 소식을 색뿐 아니라 말로도 알린다', () => {
    const call = { key: 'k', urgent: true, say: ['다음 일정에', '늦을 수 있어요!'] as [string, string] }
    const bar = (page: 'home' | 'chat') => renderToStaticMarkup(<RoutieNews value={{ mark: 'urgent' }}><BottomBar page={page} go={() => {}} /></RoutieNews>)
    expect(bar('home')).toContain('새 소식 있음')
    expect(renderToStaticMarkup(<RoutieCall call={call} onOpen={() => {}} />)).toContain('긴급 소식. 다음 일정에 늦을 수 있어요! 루티에서 확인하기')
    expect(bar('chat')).not.toContain('새 소식 있음')
  })
})
