// 루티 캐릭터: 시트에서 알맞은 칸을 잘라 보여 주는지(움직임은 브라우저에서 확인)
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RoutieRow } from '../settings/RoutieRow'
import { chooseRoutie, myRoutie, Routie } from './Routie'

const style = (html: string) => html.match(/style="([^"]*)"/)![1]

describe('Routie', () => {
  it('칸 비율(192x208)대로 크기를 잡고 시트 전체를 같은 비율로 줄인다', () => {
    const s = style(renderToStaticMarkup(<Routie size={80} />))
    expect(s).toContain('width:80px')
    expect(s).toContain('height:87px')
    expect(s).toContain('background-size:640px 783px')
  })

  it('처음 열면 인사하는 줄(4번째 줄)의 첫 칸을 보여 준다', () => {
    const s = style(renderToStaticMarkup(<Routie size={80} pose="running" />))
    expect(s).toContain('background-position:0px -261px')
  })

  it('still이면 기본 자세(첫 줄 첫 칸)로 서 있고 둥실거리지 않는다', () => {
    const html = renderToStaticMarkup(<Routie size={80} still />)
    expect(style(html)).toMatch(/background-position:(0|0px) (0|0px|-0px)/)
    expect(html).not.toContain('routie-float')
  })

  it('화면 읽기 프로그램에는 읽히지 않는다(이름은 제목이 알려 준다)', () => {
    expect(renderToStaticMarkup(<Routie />)).toContain('aria-hidden="true"')
  })
})

describe('고른 루티(#167)', () => {
  afterEach(() => vi.unstubAllGlobals())
  const browser = (search = '', saved: Record<string, string> = {}) => {
    vi.stubGlobal('window', { location: { search } })
    vi.stubGlobal('localStorage', { getItem: (k: string) => saved[k] ?? null, setItem: (k: string, v: string) => { saved[k] = v } })
  }
  it('고른 것을 기억하고, 주소의 값이 있으면 그것이 먼저다', () => {
    browser()
    expect(myRoutie()).toBe('bird')
    chooseRoutie('puppy')
    expect(myRoutie()).toBe('puppy')
    browser('?routie=cloud', { routie: 'puppy' })
    expect(myRoutie()).toBe('cloud')
  })
  it('설정에서도 지금 고른 루티를 보여 주고 바꿀 수 있다', () => {
    browser('', { routie: 'puppy' })
    const html = renderToStaticMarkup(<RoutieRow />)
    expect(html).toContain('루티 바꾸기')
    expect(html).toContain('지금은 강아지')
    expect(html).toMatch(/aria-label="강아지" aria-pressed="true"/)
    expect(html.match(/aria-pressed="false"/g)).toHaveLength(3)
  })
  it('모르는 값이거나 저장소가 막혀 있으면 아기새', () => {
    browser('?routie=toString', { routie: 'dragon' })
    expect(myRoutie()).toBe('bird')
    vi.stubGlobal('localStorage', { getItem: () => { throw new Error('막힘') }, setItem: () => { throw new Error('막힘') } })
    expect(() => chooseRoutie('mochi')).not.toThrow()
    expect(myRoutie()).toBe('bird')
  })
})
