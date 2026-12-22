import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { AirportCheck, type AirportResult } from './AirportCheck'

const data: AirportResult = {
  state: 'unconfirmed', status: 'scheduled', checked: '2026-12-17T10:20:00+09:00',
  arrival: null, mail_cancelled: false,
}

it('빈 변경 시각을 정상 운항으로 간주하지 않는다', () => {
  const html = renderToStaticMarkup(<AirportCheck result={data} />)
  expect(html).toContain('아직 확인할 수 없어요')
  expect(html).toContain('10:20 기준')
  expect(html).not.toMatch(/정상 운항|바뀐 내용이 없/)
})

it('불일치한 공항 도착 시각과 메일 결항 안내를 함께 표시한다', () => {
  const html = renderToStaticMarkup(<AirportCheck result={{ ...data, status: 'delayed',
    arrival: '2026-12-17T21:30:00+09:00', state: 'conflict', mail_cancelled: true }} />)
  expect(html).toContain('결항')
  expect(html).toContain('달라요')
  expect(html).toContain('21:30')
  expect(renderToStaticMarkup(<AirportCheck />)).toBe('')
})
