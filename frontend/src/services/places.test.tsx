// 장소 추천(#297): 쿼리, 카드 문구, 선택한 장소 전송, 늦은 응답 무시. 서버는 fetch를 바꿔 끼운다.
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { KINDS, PlaceList, placeLoader, TasteRow, type Recs } from '../pages/AddItemPage'
import type { PlaceRecommendation } from '../types/records'
import { addItem, getPlaceRecommendations } from './api'

afterEach(() => vi.unstubAllGlobals())

const place = (id: string, more: Partial<PlaceRecommendation> = {}): PlaceRecommendation => ({
  id, name: `장소 ${id}`, location: '애월', category: 'cafe', price_tier: 'low',
  duration_min: 60, travel_min: 20, travel_assumed: true, source: 'demo', match: null, ...more,
})
const ok = (body: unknown) => new Response(JSON.stringify(body), { status: 200 })
const html = (recs: Recs, picked?: string) => renderToStaticMarkup(<PlaceList title="취향에 맞는 추천" recs={recs} picked={picked} onPick={() => undefined} />)

it('시각과 종류를 쿼리로 인코딩하고, 종류가 없으면 category를 빼고 부른다', async () => {
  const fetch = vi.fn(async () => ok({ places: [], reason: '자료 없음' }))
  vi.stubGlobal('fetch', fetch)
  expect(await getPlaceRecommendations('2027-05-24T13:00', 'sea')).toEqual({ places: [], reason: '자료 없음' })
  await getPlaceRecommendations('2027-05-24T13:00')
  const urls = fetch.mock.calls.map((c) => String((c as unknown[])[0]))
  expect(urls[0]).toMatch(/\/places\/recommendations\?at=2027-05-24T13%3A00&category=sea$/)
  await getPlaceRecommendations('2027-05-24T13:00', undefined, '부산')
  expect(String((fetch.mock.calls[2] as unknown[])[0])).toMatch(/&near=%EB%B6%80%EC%82%B0$/)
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

it('관심사와 맞는 곳에만 이유를 보인다', () => {
  const out = html([place('a', { match: '카페' }), place('b')])
  expect(out).toContain('>취향에 맞는 추천</p>')
  expect(out.match(/관심사\([^)]*\)와 맞아요/g)).toEqual(['관심사(카페)와 맞아요'])
})

it('종류 버튼은 관심사 8개와 추천 없는 약속', () => {
  expect(KINDS).toHaveLength(9)
  expect(KINDS.filter((k) => !k.category).map((k) => k.label)).toEqual(['약속'])
})

it('빈 결과는 찾지 못했다고, 실패는 불러오지 못했다고 하고 안 불렀으면 아무것도 없다', () => {
  expect(html([])).toContain('조건에 맞는 장소를 찾지 못했어요 · 직접 입력해서 넣을 수 있어요')
  expect(html('failed')).toContain('추천을 불러오지 못했어요')
  expect(html(null)).toBe('')
})

it('추천을 고르면 place_id를 함께 보내고, 직접 넣으면 보내지 않는다', async () => {
  const fetch = vi.fn(async () => ok({ message: '넣었어요', trip: {} }))
  vi.stubGlobal('fetch', fetch)
  await addItem('장소 a', '2027-05-24T13:00', 'a', '부산')
  await addItem('직접 쓴 곳', '2027-05-24T13:00')
  const bodies = fetch.mock.calls.map((c) => JSON.parse(String(((c as unknown[])[1] as RequestInit).body)))
  expect(bodies).toEqual([
    { name: '장소 a', at: '2027-05-24T13:00', place_id: 'a', near: '부산' },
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

it('찾는 동안 빈 카드 3장을, 찾은 뒤에는 서버가 센 수를 보여 준다', () => {
  const loading = html('loading')
  expect(loading).toContain('가까운 장소의 영업시간과 이동시간을 확인하고 있어요')
  expect(loading.match(/animate-pulse/g)).toHaveLength(3)
  const found = renderToStaticMarkup(<PlaceList title="취향에 맞는 추천" recs={[place('a')]} info={{ total: 18, available: 9, reason: null }} onPick={() => undefined} />)
  expect(found).toContain('예시 장소 18곳 중 시간과 예산이 맞는 9곳에서 골랐어요')
})

it('실제 검색은 어디서 몇 곳을 찾았는지와 영업시간을, 모르면 미확인이라고 보인다', () => {
  const info = { total: 40, checked: 3, live: true, area: '제주 시내', reason: null }
  const out = renderToStaticMarkup(<PlaceList title="취향에 맞는 추천" info={info} onPick={() => undefined} recs={[
    place('a', { travel_assumed: false, hours_known: true, opens: '09:00', closes: '18:00' }), place('b', { hours_known: false })]} />)
  for (const text of ['제주 시내 근처에서 40곳을 찾아', '차로 20분 ', '영업 09:00~18:00', '영업시간 미확인']) expect(out).toContain(text)
  const none = (more: object) => renderToStaticMarkup(<PlaceList title="" info={{ ...info, ...more }} onPick={() => undefined} recs={[]} />)
  expect(none({ reason: '아직 국내 장소만 찾을 수 있어요.' })).toContain('아직 국내 장소만 찾을 수 있어요.')
  expect(none({ need_area: true })).toBe('') // 지역을 묻는 칸이 대신 보인다
})
