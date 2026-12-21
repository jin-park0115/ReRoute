import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'
import type { OnboardingTrip, SlackStatus } from '../../services/api'
import { Connections, connectionStatus } from './Connections'

const until = vi.hoisted(() => ({ value: 0 }))
vi.mock('../../services/googleAuth', () => ({ gmailExpiresAt: () => until.value }))

const slack = (s: Partial<SlackStatus>) => ({ phase: 'stopped', live: false, active: false, ...s }) as SlackStatus
const trip = (t: Partial<OnboardingTrip>) => t as OnboardingTrip

it('Gmail은 Gmail 여행이고 탭 권한이 살아 있을 때만, Slack은 내 계정 연결·실제 감지일 때만 켜진다', () => {
  until.value = 2000
  expect(connectionStatus(trip({ gmail_monitor: { missing: [] } }), 1000).Gmail).toBe(true)
  expect(connectionStatus(trip({ gmail_monitor: { missing: [] } }), 3000).Gmail).toBe(false)
  expect(connectionStatus(trip({ gmail_monitor: { missing: [], error: 'reconnect' } }), 1000).Gmail).toBe(false)
  expect(connectionStatus(trip({}), 1000).Gmail).toBe(false)
  expect(connectionStatus(trip({ slack: slack({ connected: true }) })).Slack).toBe(true)
  expect(connectionStatus(trip({ slack: slack({ live: true, active: true }) })).Slack).toBe(true)
  expect(connectionStatus(trip({ slack: slack({ active: true }) })).Slack).toBe(false) // 예제 채널 감지는 연동이 아니다
  expect(connectionStatus(null)).toEqual({ Gmail: false, Slack: false })
})

it('토글 상태와 안내 문구가 연동 여부를 따른다', () => {
  const html = renderToStaticMarkup(<Connections status={{ Gmail: true, Slack: false }} />)
  expect(html).toContain('Gmail 연동됨')
  expect(html).toContain('Gmail이 연동돼 있어요')
  expect(html).toContain('Slack 연동 안 됨')
  expect(html).toContain('Slack이 연동돼 있지 않아요')
})
