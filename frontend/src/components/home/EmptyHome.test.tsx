import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { EmptyHome } from './EmptyHome'

const html = (props: object) => renderToStaticMarkup(<EmptyHome go={() => {}} {...props} />)

it('일정이 없는 여행의 홈은 루티가 여행 등록을 권하고 여행 만들기 버튼을 보인다', () => {
  const page = html({ onCreate: () => {}, onAdd: () => {} })
  for (const text of ['여행을 등록해 주세요', 'routie-float', '여행 만들기', '예약 없이 직접 추가하기']) expect(page).toContain(text)
  expect(page).not.toContain('예정대로')
})

it('넣을 여행이 없거나 서버가 없으면 누를 수 없는 버튼을 그리지 않는다', () => {
  expect(html({ onCreate: () => {} })).not.toContain('직접 추가하기')
  expect(html({})).not.toContain('여행 만들기')
})
