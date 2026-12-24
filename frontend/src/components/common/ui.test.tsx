import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { Busy, Meter, WaitButton } from './ui'

it('화면 전체를 기다릴 때 루티가 인사 없이 바로 살펴본다', () => {
  const html = renderToStaticMarkup(<Busy text="예약 메일을 찾고 있어요" />)
  expect(html).toContain('background-position:0px -1304px') // 9번째 줄: 살펴보는 중
  expect(html).toContain('<b role="status" class="text-lg">예약 메일을 찾고 있어요</b>')
})

it('busy를 나눠 쓰는 버튼은 누르지 않았으면 잠기기만 한다', () => {
  const html = renderToStaticMarkup(<WaitButton busy className="btn">다른 방법 보기</WaitButton>)
  expect(html).toBe('<button type="button" disabled="" class="btn">다른 방법 보기</button>')
})

it('개수를 아는 기다림은 한 만큼 차고, 넘치거나 0이어도 깨지지 않는다', () => {
  const width = (done: number, total: number) => renderToStaticMarkup(<Meter done={done} total={total} />).match(/width:([^"]*)"/)![1]
  expect([width(3, 4), width(5, 4), width(0, 0)]).toEqual(['75%', '100%', '0%'])
})
