// 장소 추천(#297)과 직접 찾기: 쿼리, 카드 문구, 선택한 장소 전송, 늦은 응답 무시. 서버는 fetch를 바꿔 끼운다.
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { PlaceSearch, SpotList, type Found } from '../components/common/PlaceSearch'
import { MapLocations } from '../components/itinerary/MapLocations'
import { fillName, KINDS, PlaceList, placeLoader, TasteRow, type Recs } from '../pages/AddItemPage'
import { placeDetail } from '../pages/ItineraryPage'
import type { Item, PlaceRecommendation } from '../types/records'
import { addItem, getPlaceRecommendations, searchPlaces, setItemPlace, type MapLocationsResult, type Spot } from './api'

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
  await addItem('장소 a', '2027-05-24T13:00', { place_id: 'a', near: '부산' })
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

const beach: Spot = { id: 'KAKAO-1', name: '협재해수욕장', address: '제주시 한림읍 협재리', query: '제주 협재' }
const byAddress: Spot = { id: 'KAKAO-ADDR-ab', name: '제주시 첨단로 242', address: '제주시 첨단로 242', query: '제주 첨단로 242' }

it('직접 찾을 때는 쓴 말만, 고른 뒤에는 장소 ID와 찾은 말만 보낸다', async () => {
  const { query, ...row } = beach
  const fetch = vi.fn(async (url: string, _init: RequestInit) => ok(url.endsWith('/places/search') ? { places: [row], query, area: '제주' } : { message: '', trip: {} }))
  vi.stubGlobal('fetch', fetch)
  expect(await searchPlaces('협재')).toEqual({ area: '제주', places: [beach] })
  await searchPlaces('협재', true)
  await addItem('바다 산책', '2027-05-24T13:00', { place_id: beach.id, query: beach.query, category: 'sea' })
  await setItemPlace('USR-1', beach)
  expect(fetch.mock.calls.map(([url, init]) => [url.replace(/^.*(?=\/(places|items))/, ''), JSON.parse(String(init.body))])).toEqual([
    ['/places/search', { query: '협재', nationwide: false }],
    ['/places/search', { query: '협재', nationwide: true }],
    ['/items', { name: '바다 산책', at: '2027-05-24T13:00', place_id: 'KAKAO-1', query: '제주 협재', category: 'sea' }],
    ['/items/USR-1/place', { place_id: 'KAKAO-1', query: '제주 협재' }],
  ])
})

it('찾은 곳은 이름과 주소로 보이고, 못 찾아도 이름만 넣을 수 있다', () => {
  const none = () => undefined
  const list = (found: Found | null, skip = true) => renderToStaticMarkup(<SpotList found={found} busy={false} onPick={none} onNationwide={none} onSkip={skip ? none : undefined} />)
  const out = list({ area: '제주', places: [beach, byAddress] })
  for (const text of ['협재해수욕장', '제주시 한림읍 협재리', '전국에서 찾기', '장소 없이 이름만 넣기', '장소 검색 카카오']) expect(out).toContain(text)
  expect(out.match(/제주시 첨단로 242/g)).toHaveLength(1) // 주소로 찾은 곳은 같은 말을 두 번 적지 않는다
  expect(list({ area: '', places: [beach] })).not.toContain('전국에서 찾기')
  expect(list(null)).toContain('장소 없이 이름만 넣기')
  expect(list(null, false)).not.toContain('장소 없이')

  const field = (picked?: Spot) => renderToStaticMarkup(<PlaceSearch label="어디로 가나요?" picked={picked} onPick={none} />)
  expect(field()).toContain('쓴 말을 카카오에 보내 찾아요. 국내 장소만 나와요.')
  expect(field(beach)).toContain('aria-label="장소 바꾸기"')
  expect(field(beach)).toContain('협재해수욕장 골랐어요')
  expect(field(beach)).not.toContain('<input')
})

it('찾은 말로 이름을 채우되 따로 쓴 이름은 그대로 둔다', () => {
  expect(fillName({ name: '' }, '', '협재', beach)).toEqual({ name: '협재', spot: beach, filled: '협재' })
  expect(fillName({ name: '바다' }, '바다', '협재', beach).name).toBe('협재')
  expect(fillName({ name: '협재', filled: '협재' }, '', '비양도', beach).name).toBe('비양도') // 다시 찾으면 따라 바뀐다
  expect(fillName({ name: '맛집' }, '맛집', '우진해장국')).toEqual({ name: '우진해장국', filled: '우진해장국' }) // 장소 없이
  expect(fillName({ name: '바다 산책' }, '바다', '협재', beach).name).toBe('바다 산책')
  expect(fillName({ name: '약속' }, '약속', '첨단로 242', byAddress).name).toBe('약속') // 주소는 이름이 되지 않는다
})

it('내 일정은 찾은 곳의 이름과 주소를 보이고, 없으면 아직 안 정했다고 한다', () => {
  const line = (more: Partial<Item>) => renderToStaticMarkup(<>{placeDetail({ id: 'USR-1', type: 'appointment', name: '바다 산책', ...more } as Item)}</>)
  const kakao = { name: beach.name, location: beach.address }
  expect(line({ kakao, location: beach.address })).toBe('협재해수욕장 · 제주시 한림읍 협재리')
  expect(line({ kakao, location: beach.address, name: beach.name })).toBe('제주시 한림읍 협재리')
  expect(line({ kakao, location: '서귀포시 중문' })).toBe('서귀포시 중문') // 장소가 바뀌면 옛 이름을 붙이지 않는다
  expect(line({ location: '협재', name: '협재' })).toBe('')
  // 다시 열었는데 카카오가 안 되면 링크나 찾은 말로 확인하게 한다
  expect(line({ place_id: 'KAKAO-1', place_query: '제주 협재' })).toContain('href="https://place.map.kakao.com/1"')
  expect(line({ place_id: byAddress.id, place_query: byAddress.query })).toBe('제주 첨단로 242')
  expect(line({})).toBe('장소를 아직 안 정했어요')
})

it('약속의 장소는 지도 위 상자가 아니라 목록에서 정한다', () => {
  const choices = [{ label: '협재해수욕장 · 제주시', point: { latitude: 33.39, longitude: 126.23 } }]
  const box = (items: Partial<Item>[], results: MapLocationsResult = {}) => renderToStaticMarkup(<MapLocations items={items as Item[]}
    lookup={{ key: '', results, picked: {}, choose: () => undefined, retry: () => undefined }} />)
  const walk = { id: 'USR-1', type: 'appointment', name: '협재' } as const
  const stay = { id: 'BOOK-1', type: 'hotel', name: '협재 펜션' } as const
  const asked = box([walk], { 'USR-1': { choices } })
  expect(asked).toContain('장소를 정하면 지도에도 보여 드려요.')
  expect(asked).not.toContain('<button')
  expect(box([{ ...walk, place_id: 'KAKAO-1' }])).toContain('정해 둔 장소를 지금은 불러오지 못했어요.')
  expect(box([stay], { 'BOOK-1': { choices } })).toContain('맞는 장소를 골라 주세요.')
  expect(box([stay])).toContain('위치 다시 찾기')
})
