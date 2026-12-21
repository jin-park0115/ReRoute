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

  it('메일에 없는 값만 표시하고 정상 권한에는 재연결을 요구하지 않는다', () => {
    vi.mocked(gmailExpiresAt).mockReturnValue(Date.now() + 60000)
    const html = renderToStaticMarkup(<GmailNotice monitor={{ missing: ['렌터카 영업 마감', '공항 수하물 소요 시간'] }} />)
    expect(html).toContain('렌터카 영업 마감')
    expect(html).toContain('메일에 없는 이동 정보 2개') // 한 줄로 접힘
    expect(html).toContain('공항 수하물 소요 시간')
    expect(html).not.toContain('Gmail 다시 연결')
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
