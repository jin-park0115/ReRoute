import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { AccountPage } from './AccountPage'
import { BookingsPage } from './BookingsPage'
import { resumeBookings } from '../services/googleAuth'

vi.mock('../services/googleAuth', async importOriginal => ({
  ...await importOriginal<typeof import('../services/googleAuth')>(), resumeBookings: vi.fn(() => false),
}))

vi.mock('../services/session', async importOriginal => ({
  ...await importOriginal<typeof import('../services/session')>(), personal: true, readSession: () => null,
}))
vi.mock('../components/chat/Routie', () => ({ Routie: () => null, myRoutie: () => 'test' }))

describe('로그인과 선택 권한 화면', () => {
  it('첫 화면에는 기본 로그인 버튼 한 개와 공개 방침을 표시한다', () => {
    const html = renderToStaticMarkup(<AccountPage />)
    expect(html.match(/<button/g)).toHaveLength(1)
    expect(html).toContain('Google로 로그인</button>')
    expect(html).toContain('href="/privacy.html"')
    expect(html).not.toContain('로그인하고 내 Gmail 연결')
  })

  it('연결 전 예약 화면은 오류 대신 연결과 건너뛰기를 제공한다', () => {
    const html = renderToStaticMarkup(<BookingsPage go={vi.fn()} onCreate={vi.fn()} />)
    expect(html).toContain('본문 최대 4,000자')
    expect(html).toContain('OpenAI 또는 Anthropic')
    expect(html).toContain('메일함 전체를 읽는 권한')
    expect(html).toContain('href="/privacy.html"')
    expect(html).toContain('동의하고 Gmail 연결하기')
    expect(html).toContain('항공편이 늦거나 결항되면')
    expect(html).toContain('Gmail 없이 계속하기')
    expect(html).not.toContain('role="alert"')
    expect(html).not.toContain('연결이 끝나지 않았어요')
  })

  it('부분 동의 후 복귀하면 권한 안내와 재연결·건너뛰기를 모두 보여준다', () => {
    vi.mocked(resumeBookings).mockReturnValueOnce(true)
    const html = renderToStaticMarkup(<BookingsPage go={vi.fn()} onCreate={vi.fn()} />)
    expect(html).toContain('Gmail 연결이 끝나지 않았어요')
    expect(html).toContain('동의하고 Gmail 연결하기')
    expect(html).toContain('Gmail 없이 계속하기')
  })
})
