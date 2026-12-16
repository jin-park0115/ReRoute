// 루티 캐릭터: 시트에서 알맞은 칸을 잘라 보여 주는지(움직임은 브라우저에서 확인)
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { Routie } from './Routie'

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

  it('화면 읽기 프로그램에는 읽히지 않는다(이름은 제목이 알려 준다)', () => {
    expect(renderToStaticMarkup(<Routie />)).toContain('aria-hidden="true"')
  })
})
