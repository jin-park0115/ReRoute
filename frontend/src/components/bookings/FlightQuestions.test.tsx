import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'
import type { FlightQuestion } from '../../types/records'
import { FlightQuestions } from './FlightQuestions'

const q: FlightQuestion = { id: 'mail-1', flight: 'RR901', kind: 'delay', received: '2027-01-15T00:00:00+00:00',
  arrive: '2027-01-15T22:40:00+09:00', after: '2027-01-16T00:10:00+09:00' }
const html = (x: FlightQuestion) => renderToStaticMarkup(<FlightQuestions questions={[x]} onAnswer={vi.fn()} />)

it('지연은 편명과 시각만 요약하고 확인 전이라고 묻는다', () => {
  for (const text of ['RR901편이 지연됐다는 메일이 왔어요', '22:40 → 1월 16일 00:10 (1시간 30분 늦어짐)', '발신자 미확인, 항공사 앱에서 확인해 주세요', '맞아요', '시각이 달라요', '아니에요'])
    expect(html(q)).toContain(text)
  expect(html({ ...q, after: '2027-01-15T22:00:00+09:00' })).toContain('빨라졌다는')
})

it('시각을 못 읽었으면 맞다고 하는 대신 시각을 묻는다', () => {
  const out = html({ ...q, kind: 'unclear', after: undefined })
  expect(out).toContain('시각 입력')
  expect(out).not.toContain('맞아요')
  expect(html({ ...q, kind: 'cancelled', after: undefined })).toContain('결항됐다는')
  expect(renderToStaticMarkup(<FlightQuestions onAnswer={vi.fn()} />)).toBe('')
})
