import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { gmailExpiresAt } from '../../services/googleAuth'
import { FlightNotice, GmailNotice, refreshEvery } from './GmailNotice'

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

it('설정 화면에서는 재연결을 짧게 안내하고, 감지 동의는 루티 화면 Gmail 토글로 옮겼다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(0)
  const html = renderToStaticMarkup(<GmailNotice compact tripId="one" onUpdate={vi.fn()}
    monitor={{ missing: [], watch: { status: 'off' } }} />)
  expect(html).toContain('Gmail 다시 연결')
  expect(html).not.toContain('저장된 일정은 그대로')
  expect(html).not.toContain('앱을 닫아도 지연·결항 확인하기')
})

it('탭에 토큰이 없어도 서버 감지 중이면 결항을 표시하고 재연결을 묻지 않는다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(0)
  const html = renderToStaticMarkup(<GmailNotice tripId="one" compact monitor={{ missing: [],
    watch: { status: 'active' }, notice: { flight: 'RR901', cancelled: true } }} />)
  expect(html).toContain('RR901 결항 안내')
  expect(html).not.toContain('새 메일 확인이 멈췄어요')
})

it('서버 감지를 켜지 않아도 Gmail이 연결돼 있으면 새로고침 없이 새 메일을 확인한다', () => {
  expect(refreshEvery(false, true)).toBeGreaterThan(60000) // 서버의 여행별 조회 간격보다 짧으면 헛조회가 된다
  expect(refreshEvery(true, false)).toBe(15000)
  expect(refreshEvery(false, false)).toBe(0)
})

it('저장소 장애를 감지 성공이나 권한 만료로 안내하지 않는다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(0)
  const html = renderToStaticMarkup(<GmailNotice tripId="one" monitor={{ missing: [], watch: { status: 'unavailable' } }} />)
  expect(html).not.toContain('새 메일 확인이 멈췄어요')
})

it('지연의 자세한 안내는 루티에만 두고, 결항과 확인할 변경은 다른 화면에도 표시한다', () => {
  vi.mocked(gmailExpiresAt).mockReturnValue(Date.now() + 60000)
  const late = { missing: [], notice: { flight: 'RR901', after: '2027-01-15T12:40:00+09:00', priority: '12:10 약속을 먼저 확인하세요.' } }
  expect(renderToStaticMarkup(<GmailNotice monitor={late} />)).toBe('')
  const chat = renderToStaticMarkup(<FlightNotice monitor={late} />)
  expect(chat).toContain('12:40')
  expect(chat).toContain('12:10 약속')
  expect(chat).toContain('등록된 항공사 메일로 확인됨')
  const mine = renderToStaticMarkup(<FlightNotice monitor={{ missing: [], notice: { ...late.notice, user_confirmed: true } }} />)
  expect(mine).toContain('직접 확인한 정보')
  expect(mine).not.toContain('확인됨')
  for (const [notice, text] of [[{ flight: 'RR901', cancelled: true }, '결항 안내'], [{ flight: 'RR901', unclear: true }, '변경 내용을 확인해 주세요']] as const)
    expect(renderToStaticMarkup(<GmailNotice monitor={{ missing: [], notice }} />)).toContain(text)
})
