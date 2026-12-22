import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import type { ServerTrip } from '../types/records'
import { ChangeReview } from './ChangeReview'

function render(status: NonNullable<ServerTrip['response_review']>['status']) {
  const action = status === 'ready' ? '이동을 보류해 주세요.' : null
  return renderToStaticMarkup(<ChangeReview busy={false} onAction={() => {}}
    review={{ key: 'k', status, entries: [{ reason: '강풍', action }] }} />)
}

it('동의 전에는 검토 범위와 요청 버튼만 보인다', () => {
  const html = render('available')
  expect(html).toContain('외부 AI')
  expect(html).toContain('동의하고 대응 순서 보기')
  expect(html).not.toContain('승인')
})

it('계획은 검토 전용이고 숨긴 안내는 표시하지 않는다', () => {
  expect(render('ready')).toContain('1. 이동을 보류해 주세요.')
  expect(render('ready')).toContain('일정은 그대로')
  expect(render('ready')).not.toContain('동의하고')
  expect(render('dismissed')).toBe('')
})

it('판단 보류 시 근거는 남기고 재호출하지 않는다', () => {
  expect(render('hold')).toContain('강풍')
  expect(render('hold')).toContain('정하지 못했어요')
  expect(render('running')).not.toContain('동의하고')
})

it('호출이 실패한 경우에만 재동의 버튼을 보여 준다', () => {
  expect(render('retry')).toContain('동의하고 다시 검토하기')
  expect(render('retry')).toContain('외부 AI')
  expect(render('hold')).not.toContain('다시 검토하기')
})
