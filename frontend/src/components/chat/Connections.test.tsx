import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'
import type { OnboardingTrip, SlackStatus } from '../../services/api'
import { Connections, connectionStatus } from './Connections'

const until = vi.hoisted(() => ({ value: 0 }))
vi.mock('../../services/googleAuth', () => ({ gmailExpiresAt: () => until.value, googleRedirect: vi.fn() }))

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

it('연결 상태 표시가 연동 여부를 따른다', () => {
  const html = renderToStaticMarkup(<Connections status={{ Gmail: true, Slack: false }} />)
  const [gmail, slackPart] = html.split('aria-label="Slack"')
  expect(gmail).toContain('연결됨')
  expect(gmail).not.toContain('연결 안 됨')
  expect(slackPart).toContain('연결 안 됨')
})

it('감지를 쓸 수 있는 여행에서는 Gmail 토글이 자동 감지를 켜고 끈다', () => {
  const render = (status?: 'off' | 'active' | 'reconnect') => renderToStaticMarkup(<Connections status={{ Gmail: true, Slack: false }}
    trip={trip({ instance_id: 'one', gmail_monitor: { missing: [], ...(status && { watch: { status } }) } })} onUpdate={vi.fn()} />)
  const off = render('off')
  expect(off).toContain('role="switch"')
  expect(off).toContain('aria-checked="false"')
  expect(off).toContain('동의하고 Google에서 켜기')
  expect(off).not.toContain('끄면 저장한 권한도 지워요')
  const on = render('active')
  expect(on).toContain('aria-checked="true"')
  expect(on).toContain('끄면 저장한 권한도 지워요')
  expect(on).not.toContain('동의하고 Google에서 켜기')
  expect(render('reconnect')).toContain('권한이 만료됐어요')
  // 감지 설정이 없는 여행은 지금처럼 연결 상태만 보여 준다
  const plain = render()
  expect(plain).not.toContain('role="switch"')
  expect(plain).toContain('연결됨')
})
