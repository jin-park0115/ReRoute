// 온보딩(#167): 성향 표와 취향 카드. 서버는 부르지 않는다.
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, it, vi } from 'vitest'
import { InterestCards, OnboardingPage } from '../pages/OnboardingPage'
import { ApiError, setOption } from './api'
import { changedOptions, GROUP_TITLES, INTERESTS, needsOnboarding, personality, pickedOptions, SCREENS, toggleCard, type Traveler } from './onboarding'

afterEach(() => vi.unstubAllGlobals())

it('두 화면에서 고른 7개 기본값을 함께 저장한다', () => {
  const keys = SCREENS.map(screen => [...new Set(screen.cards.flatMap(c => Object.keys(c.set)))].sort())
  expect(keys).toEqual([
    ['allow_flight_change', 'buffer_min', 'decide_style', 'max_extra_cost'],
    ['checked_bag', 'heavy_luggage', 'preferred_transport'],
  ])
  expect(pickedOptions(['save', 'tight', 'compare', 'fixed', 'light', 'taxi'])).toEqual({
    max_extra_cost: 10000, buffer_min: 0, decide_style: 'compare', allow_flight_change: false,
    checked_bag: false, heavy_luggage: false, preferred_transport: 'taxi',
  })
})

it('4축 조합 16개에 서로 다른 성향 이름이 있다', () => {
  const all = [50000, 0].flatMap((max_extra_cost) => (['pick', 'compare'] as const).flatMap((decide_style) =>
    [30, 0].flatMap((buffer_min) => [true, false].map((allow_flight_change) =>
      personality({ max_extra_cost, decide_style, buffer_min, allow_flight_change })))))
  expect(new Set(all.map((p) => p.name)).size).toBe(16)
})

it('이슈의 예와 기본값', () => {
  const t: Traveler = { max_extra_cost: 30000, decide_style: 'compare', buffer_min: 15, allow_flight_change: true }
  expect(personality(t).name).toBe('꼼꼼한 시간파')
  expect(personality({ max_extra_cost: 50000 }).axes).toEqual(['시간', '확인', '모험', '유연']) // 모두 건너뜀
})

it('여러 개 고르되 반대인 카드는 하나만, 고르지 않은 설정은 보내지 않는다', () => {
  const picked = ['fast', 'relaxed', 'save', 'light'].reduce(toggleCard, [] as string[])
  expect(picked).toEqual(['relaxed', 'save', 'light'])
  expect(pickedOptions(picked)).toEqual({ max_extra_cost: 10000, buffer_min: 30, checked_bag: false, heavy_luggage: false })
  expect(pickedOptions(toggleCard(['fast'], 'fast'))).toEqual({})
})

it('첫 화면은 큰 카드 8개와 건너뛰기, 고르기 전에는 다음을 누를 수 없다', () => {
  const html = renderToStaticMarkup(<OnboardingPage r={{ openChat: vi.fn() }} base={{}} onDone={() => undefined} />)
  expect(html).toContain('어떤 여행이 좋아요?')
  expect(html.match(/aria-pressed="false"/g)).toHaveLength(SCREENS[0].cards.length)
  expect(html).toContain('건너뛰기')
  expect(html).toContain('나중에 바꿀 수 있어요')
  expect(html.replaceAll('<!-- -->', '')).toContain('>1/3<') // 취향 2화면 + 관심사
  expect(html).toMatch(/disabled=""[^>]*>하나 이상 골라 주세요/)
  // 카테고리마다 소제목이 붙는다
  for (const t of ['비용', '여유 시간', '고르는 방식', '비행기']) expect(html).toContain(`>${t}</h2>`)
  expect(SCREENS.flatMap((s) => s.cards).every((c) => GROUP_TITLES[c.group])).toBe(true)
})

it('새 여행에서 다시 고를 때는 이번 여행의 취향이라고 알리고, 건너뛸 수 있다', () => {
  const html = renderToStaticMarkup(<OnboardingPage again r={{ openChat: vi.fn() }} base={{}} onBack={() => undefined} onDone={() => undefined} />)
  expect(html).toContain('이번 여행의 취향이에요. 건너뛰면 평소 취향을 써요.')
  expect(html).toContain('건너뛰기')
  expect(html).toContain('aria-label="보던 여행으로 돌아가기"')
})

it('돌아갈 여행이 있을 때만 첫 화면에 뒤로가기가 있다', () => {
  const first = (onBack?: () => void) =>
    renderToStaticMarkup(<OnboardingPage r={{ openChat: vi.fn() }} base={{}} onBack={onBack} onDone={() => undefined} />)
  expect(first(() => undefined)).toContain('aria-label="보던 여행으로 돌아가기"')
  expect(first()).not.toContain('돌아가기')
})

it('관심사는 여러 개 함께 저장하고, 안 고르면 보내지 않는다', () => {
  expect(pickedOptions(['save'], ['cafe', 'sea', 'art'])).toEqual({ max_extra_cost: 10000, place_interests: ['cafe', 'sea', 'art'] })
  expect(pickedOptions(['save'], [])).toEqual({ max_extra_cost: 10000 })
})

it('관심사 카드 8개: 다른 온보딩 카드와 같은 크기이고 고른 것만 눌린 상태다', () => {
  const html = renderToStaticMarkup(<InterestCards picked={['cafe', 'sea']} onChange={() => undefined} />)
  expect(html).toContain('role="group" aria-label="관심사"')
  expect(html.match(/min-h-\[124px\]/g)).toHaveLength(8)
  expect(html.match(/aria-pressed="true"/g)).toHaveLength(2)
  for (const { label } of INTERESTS) expect(html).toContain(label)
})

it('온보딩은 아직 안 했고 끝나지 않은 여행에서만 뜬다', () => {
  const fresh = { onboarded: false }
  expect(needsOnboarding(fresh)).toBe(true)
  expect(needsOnboarding({ ...fresh, onboarded: true })).toBe(false)
  expect(needsOnboarding({ ...fresh, expires_at: '2027-01-01' })).toBe(false)
})

it('저장이 400이면 서버가 준 이유로 실패한다', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: '예 또는 아니오로 골라 주세요' }), { status: 400 })))
  await expect(setOption('can_drive', 0)).rejects.toEqual(new ApiError(400, '예 또는 아니오로 골라 주세요'))
})

it('changedOptions: 같은 값과 순서만 다른 목록은 빼고, 모름(null)으로 바꾼 것은 넣는다', () => {
  expect(changedOptions({ max_extra_cost: 10000, must_keep: ['A', 'B'], checked_bag: true },
    { max_extra_cost: 10000, must_keep: ['B', 'A'], checked_bag: null })).toEqual([['checked_bag', null]])
})
