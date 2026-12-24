import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { DateField, DateSheet } from './DateField'

const sheet = (props: object) => renderToStaticMarkup(
  <DateSheet title="날짜" value={{ start: '', end: '' }} onChange={() => {}} onClose={() => {}} {...props} />)
const day = (html: string, label: string) => html.match(new RegExp(`<button[^>]*aria-label="${label.replace(/[()]/g, '\\$&')}[^>]*>`))?.[0] ?? ''

it('칸에는 고른 기간을, 고르기 전에는 안내를 보인다', () => {
  const field = (start: string, end: string) => renderToStaticMarkup(<DateField range label="여행 기간" title="" value={{ start, end }} onChange={() => {}} />)
  expect(field('2027-01-15', '2027-01-17')).toContain('1월 15일 ~ 1월 17일')
  expect(field('', '')).toContain('날짜를 골라 주세요')
})

it('기간은 가는 날과 오는 날을 알리고, 60일을 넘으면 정할 수 없다', () => {
  const ok = sheet({ range: true, value: { start: '2027-01-15', end: '2027-01-17' } })
  expect(ok).toContain('2박 3일')
  expect(day(ok, '2027년 1월 15일 (금), 가는 날')).toContain('aria-pressed="true"')
  expect(day(ok, '2027년 1월 17일 (일), 오는 날')).toContain('aria-pressed="true"')
  const long = sheet({ range: true, value: { start: '2027-01-15', end: '2027-04-15' } })
  expect(long).toContain('60일까지')
  expect(long).toMatch(/<button[^>]*disabled=""[^>]*>이 날짜로 정하기/)
})

it('고를 수 없는 날짜와 달은 누를 수 없다', () => {
  const html = sheet({ min: '2027-05-24', max: '2027-05-26', value: { start: '2027-05-25', end: '' } })
  expect(day(html, '2027년 5월 23일 (일)')).toContain('disabled=')
  expect(day(html, '2027년 5월 24일 (월)')).not.toContain('disabled=')
  expect(day(html, '2027년 5월 27일 (목)')).toContain('disabled=')
  expect(day(html, '이전 달')).toContain('disabled=')
  expect(day(html, '다음 달')).toContain('disabled=')
})
