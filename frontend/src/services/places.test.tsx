// 장소 추천(#297): 쿼리, 카드 문구, 선택한 장소 전송, 늦은 응답 무시. 서버는 fetch를 바꿔 끼운다.
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { PlaceList, placeLoader, TasteRow, type Recs } from '../pages/AddItemPage'
import type { PlaceRecommendation } from '../types/records'
import { addItem, getPlaceRecommendations } from './api'

afterEach(() => vi.unstubAllGlobals())

const place = (id: string, more: Partial<PlaceRecommendation> = {}): PlaceRecommendation => ({
  id, name: `장소 ${id}`, location: '애월', category: 'cafe', price_tier: 'low',
  duration_min: 60, travel_min: 20, travel_assumed: true, source: 'demo', ...more,
})
const ok = (body: unknown) => new Response(JSON.stringify(body), { status: 200 })
const html = (recs: Recs, picked?: string) => renderToStaticMarkup(<PlaceList recs={recs} picked={picked} onPick={() => undefined} />)

it('시각과 종류를 쿼리로 인코딩하고, 종류가 없으면 category를 빼고 부른다', async () => {
  const fetch = vi.fn(async () => ok({ places: [], reason: '자료 없음' }))
  vi.stubGlobal('fetch', fetch)
  expect(await getPlaceRecommendations('2027-05-24T13:00', 'sea')).toEqual({ places: [], reason: '자료 없음' })
  await getPlaceRecommendations('2027-05-24T13:00')
  const urls = fetch.mock.calls.map((c) => String((c as unknown[])[0]))
  expect(urls[0]).toMatch(/\/places\/recommendations\?at=2027-05-24T13%3A00&category=sea$/)
  expect(urls[1]).toMatch(/\/places\/recommendations\?at=2027-05-24T13%3A00$/)
})

it('추천은 3장까지, 머무는 시간·가정 이동시간·가격대를 쉬운 말로 보인다', () => {
  const out = html([
    place('a'), place('b', { travel_min: null, travel_assumed: false, price_tier: null }),
    place('c', { price_tier: 'high', travel_assumed: false, duration_min: 90 }), place('d'),
  ], 'b')
  expect(out.match(/aria-pressed=/g)).toHaveLength(3)
  expect(out).not.toContain('장소 d')
  for (const text of ['머무는 시간 60분', '예상 이동 20분(가정)', '1만 원 이하', '이동시간 미확인', '가격 정보 없음', '3만 원 넘게', '예상 이동 20분 ']) {
    expect(out).toContain(text)
  }
  expect(out).toMatch(/aria-pressed="true"[^>]*>(?:(?!<button).)*장소 b/)
})

it('빈 결과는 자료 없음, 실패는 불러오지 못했다고 하고 안 불렀으면 아무것도 없다', () => {
  expect(html([])).toContain('자료 없음 · 직접 입력해서 넣을 수 있어요')
  expect(html('failed')).toContain('추천을 불러오지 못했어요')
  expect(html(null)).toBe('')
})

it('추천을 고르면 place_id를 함께 보내고, 직접 넣으면 보내지 않는다', async () => {
  const fetch = vi.fn(async () => ok({ message: '넣었어요', trip: {} }))
  vi.stubGlobal('fetch', fetch)
  await addItem('장소 a', '2027-05-24T13:00', 'a')
  await addItem('직접 쓴 곳', '2027-05-24T13:00')
  const bodies = fetch.mock.calls.map((c) => JSON.parse(String(((c as unknown[])[1] as RequestInit).body)))
  expect(bodies).toEqual([
    { name: '장소 a', at: '2027-05-24T13:00', place_id: 'a' },
    { name: '직접 쓴 곳', at: '2027-05-24T13:00' },
  ])
})

it('늦게 온 이전 응답은 버리고 마지막 부름만 보여 준다', async () => {
  const replies: ((r: Response) => void)[] = []
  vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>((done) => replies.push(done))))
  const shown: Recs[] = []
  const load = placeLoader((r) => shown.push(r))
  load('2027-05-24T13:00', 'cafe')
  load('2027-05-24T14:00', 'sea')
  replies[1](ok({ places: [place('new')], reason: null }))
  await vi.waitFor(() => expect(shown.at(-1)).toEqual([place('new')]))
  replies[0](ok({ places: [place('old')], reason: null }))
  await new Promise((r) => setTimeout(r, 10))
  expect(shown).toEqual(['loading', 'loading', [place('new')]])
  load(null) // 약속을 고르거나 시연 모드면 비운다
  expect(shown.at(-1)).toBeNull()
})

it('실패하면 실패로 보인다', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 500 })))
  const shown: Recs[] = []
  placeLoader((r) => shown.push(r))('2027-05-24T13:00')
  await vi.waitFor(() => expect(shown).toEqual(['loading', 'failed']))
})

it('속도·예산은 일정 추가 화면에서 고르고, 지금 값은 추천 응답에서 받는다', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ok({ places: [place('a')], reason: null, pace: 'slow', place_budget: 'low' })))
  const tastes: unknown[] = []
  placeLoader(() => undefined, (t) => tastes.push(t))('2027-05-25T10:00')
  await vi.waitFor(() => expect(tastes).toEqual([{ pace: 'slow', place_budget: 'low' }]))

  const out = renderToStaticMarkup(<TasteRow taste={{ pace: 'slow', place_budget: 'low' }} busy={false} onPick={() => undefined} />)
  expect(out).toContain('aria-label="여행 속도"')
  expect(out).toContain('aria-label="장소 예산"')
  expect(out.match(/aria-pressed="true"/g)).toHaveLength(2)
  expect(out).toMatch(/aria-pressed="true"[^>]*>느긋하게 90분/)
  expect(out).toMatch(/aria-pressed="true"[^>]*>1만 원 이하/)
  // 응답 전에는 아무것도 고른 것으로 보이지 않는다
  expect(renderToStaticMarkup(<TasteRow taste={null} busy={false} onPick={() => undefined} />)).not.toContain('aria-pressed="true"')
})

it('실패하면 지금 값을 바꾸지 않는다', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 500 })))
  const tastes: unknown[] = []
  const shown: Recs[] = []
  placeLoader((r) => shown.push(r), (t) => tastes.push(t))('2027-05-25T10:00')
  await vi.waitFor(() => expect(shown).toEqual(['loading', 'failed']))
  expect(tastes).toEqual([])
})
