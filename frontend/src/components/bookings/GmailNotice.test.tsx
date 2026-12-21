import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { gmailExpiresAt } from '../../services/googleAuth'
import { GmailNotice } from './GmailNotice'

vi.mock('../../services/googleAuth', () => ({ gmailExpiresAt: vi.fn() }))

afterEach(() => vi.restoreAllMocks())

describe('진행 중인 개인 Gmail 여행', () => {
  it.each([0, Date.now() - 1000])('새로고침이나 만료 시 재연결을 안내한다 (%s)', until => {
    vi.mocked(gmailExpiresAt).mockReturnValue(until)
    const html = renderToStaticMarkup(<GmailNotice monitor={{ missing: [] }} />)
    expect(html).toContain('Gmail 다시 연결')
    expect(html).toContain('저장된 일정은 그대로')
    const chat = renderToStaticMarkup(<GmailNotice compact monitor={{ missing: ['렌터카 영업 마감'] }} />)
    expect(chat).toContain('Gmail 다시 연결')
    expect(chat).not.toContain('렌터카 영업 마감')
  })

  it('정상 연결 중에는 누락된 이동 정보가 있어도 안내를 표시하지 않는다', () => {
    vi.mocked(gmailExpiresAt).mockReturnValue(Date.now() + 60000)
    const html = renderToStaticMarkup(<GmailNotice monitor={{ missing: ['렌터카 영업 마감', '공항 수하물 소요 시간'] }} />)
    expect(html).toBe('')
  })

  it('Google이 거부한 권한과 일시적인 장애를 구분한다', () => {
    vi.mocked(gmailExpiresAt).mockReturnValue(Date.now() + 60000)
    const render = (error?: 'unavailable' | 'reconnect') =>
      renderToStaticMarkup(<GmailNotice monitor={{ missing: [], error }} />)
    expect(render('reconnect')).toContain('Gmail 다시 연결')
    expect(render('unavailable')).toContain('잠시 후')
    expect(render('unavailable')).not.toContain('Gmail 다시 연결')
    expect(render()).toBe('')
  })
})

it('설정 화면에서는 재연결을 짧게 안내하고 여행별 감지 동의 버튼도 유지한다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(0)
  const html = renderToStaticMarkup(<GmailNotice compact tripId="one" onUpdate={vi.fn()}
    monitor={{ missing: [], watch: { status: 'off' } }} />)
  expect(html).toContain('Gmail 다시 연결')
  expect(html).not.toContain('저장된 일정은 그대로')
  expect(html).toContain('앱을 닫아도 지연·결항 확인하기')
})

it('탭에 토큰이 없어도 서버 감지와 결항을 표시하고 중지할 수 있다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(0)
  const html = renderToStaticMarkup(<GmailNotice tripId="one" compact monitor={{ missing: [],
    watch: { status: 'active' }, notice: { flight: 'RR901', cancelled: true } }} />)
  expect(html).toContain('자동 감지 중')
  expect(html).toContain('RR901 결항 안내')
  expect(html).toContain('감지 중지')
  expect(html).not.toContain('새 메일 확인이 멈췄어요')
})

it('감지 설정이 있는 여행에서만 별도 동의를 제안한다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(Date.now() + 60000)
  const html = renderToStaticMarkup(<GmailNotice tripId="one" monitor={{ missing: [], watch: { status: 'off' } }} />)
  expect(html).toContain('앱을 닫아도 지연·결항 확인하기')
  expect(html).not.toContain('감지 중지')
})

it('저장소 장애를 감지 성공이나 권한 만료로 안내하지 않는다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(0)
  const html = renderToStaticMarkup(<GmailNotice tripId="one" monitor={{ missing: [], watch: { status: 'unavailable' } }} />)
  expect(html).toContain('자동 감지 상태를 확인하지 못했어요')
  expect(html).not.toContain('앱을 닫아도 확인해요')
  expect(html).not.toContain('새 메일 확인이 멈췄어요')
})

it('탭에서 감지한 지연에도 먼저 조정할 일정을 표시한다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(Date.now() + 60000)
  const html = renderToStaticMarkup(<GmailNotice compact monitor={{ missing: [],
    notice: { flight: 'RR901', after: '2027-01-15T12:40:00+09:00', priority: '12:10 약속을 먼저 확인하세요.' } }} />)
  expect(html).toContain('12:40')
  expect(html).toContain('12:10 약속')
  expect(html).not.toContain('자동 감지 중')
})
