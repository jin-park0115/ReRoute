// 온보딩(#167): 취향 카드와 성향 표. 모두 코드에 고정한 문장이고 모델을 부르지 않는다.
import type { PlaceCategory, UserOptions } from '../types/records'

/** 서버의 여행 설정(TripState.traveler). 건너뛴 값은 없을 수 있다 */
export type Traveler = Partial<UserOptions> & { decide_style?: 'pick' | 'compare'; buffer_min?: number; can_drive?: boolean }
export type OptionName = keyof Traveler

/** 고를 수 있는 카드. 같은 group은 하나만 고를 수 있다(서로 반대이거나 하나만 되는 것). multi면 여러 개. 고르지 않으면 지금 값을 그대로 둔다 */
export interface TasteCard { id: string; group: string; label: string; hint: string; set: Traveler; multi?: boolean }
const card = (id: string, group: string, label: string, hint: string, set: Traveler): TasteCard => ({ id, group, label, hint, set })
const interest = (id: PlaceCategory, label: string, hint: string): TasteCard =>
  ({ ...card(id, 'interests', label, hint, { place_interests: [id] }), multi: true })

export const SCREENS: { title: string; cards: TasteCard[] }[] = [
  { title: '어떤 여행이 좋아요?', cards: [
    // 금액은 설정 화면의 금액 버튼 중 가장 큰 값과 작은 값. 0원이면 5,500원 리무진까지 빠져 추천이 없어진다(S1·S5에서 확인)
    card('fast', 'money', '빨리 도착이 최고', '늦을 것 같으면 5만 원까지 더 써요', { max_extra_cost: 50000 }),
    card('save', 'money', '돈은 아끼고 싶어요', '더 쓰는 건 1만 원까지만요', { max_extra_cost: 10000 }),
    card('relaxed', 'buffer', '여유 있게', '30분쯤 넉넉하게 움직여요', { buffer_min: 30 }),
    card('tight', 'buffer', '빠듯해도 괜찮아요', '딱 맞춰 가도 좋아요', { buffer_min: 0 }),
    card('pick', 'style', '루티가 골라 줘요', '제일 나은 하나만 볼래요', { decide_style: 'pick' }),
    card('compare', 'style', '직접 고를래요', '후보를 비교해 볼래요', { decide_style: 'compare' }),
    card('flex', 'flight', '비행기 바꿔도 돼요', '더 나은 편이 있다면요', { allow_flight_change: true }),
    card('fixed', 'flight', '비행기는 그대로', '예약한 편을 탈래요', { allow_flight_change: false }),
  ] },
  { title: '평소 짐과 이동 수단은 어때요?', cards: [
    card('heavy', 'bag', '짐이 많아요', '맡기는 짐이 있고 무거워요', { checked_bag: true, heavy_luggage: true }),
    card('light', 'bag', '가볍게 떠나요', '기내 가방만 들고 가요', { checked_bag: false, heavy_luggage: false }),
    card('taxi', 'transport', '택시가 편해요', '문 앞까지 한 번에', { preferred_transport: 'taxi' }),
    card('limousine', 'transport', '리무진이 좋아요', '앉아서 편하게', { preferred_transport: 'limousine' }),
    card('public', 'transport', '대중교통이 좋아요', '버스·지하철로', { preferred_transport: 'public' }),
    card('any', 'transport', '이동은 다 좋아요', '그때그때 골라요', { preferred_transport: 'any' }),
  ] },
  // 장소 추천(#297): 머무는 시간 90·60·30분, 가격대는 1만·3만 원 기준
  { title: '어떤 곳에 가고 싶어요?', cards: [
    interest('food', '맛집', '제주 맛을 찾아요'),
    interest('cafe', '카페', '쉬어 가는 자리'),
    interest('sea', '바다', '해변과 바닷길'),
    interest('sightseeing', '관광지', '꼭 가 볼 명소'),
    interest('photo', '사진 명소', '남길 만한 풍경'),
    interest('shopping', '쇼핑', '기념품과 시장'),
    card('pace_slow', 'pace', '느긋하게', '한 곳에 90분쯤', { pace: 'slow' }),
    card('pace_normal', 'pace', '보통', '한 곳에 60분쯤', { pace: 'normal' }),
    card('pace_fast', 'pace', '알차게', '30분씩 여러 곳', { pace: 'fast' }),
    card('budget_low', 'place_budget', '1만 원 이하', '가볍게 즐겨요', { place_budget: 'low' }),
    card('budget_mid', 'place_budget', '3만 원 이하', '적당히 써요', { place_budget: 'mid' }),
    card('budget_high', 'place_budget', '좋은 곳이면 더 써도 돼요', '3만 원이 넘어도 괜찮아요', { place_budget: 'high' }),
    card('budget_any', 'place_budget', '상관없어요', '가격은 안 따져요', { place_budget: 'any' }),
  ] },
]
const CARDS = SCREENS.flatMap((s) => s.cards)

/** 화면 안에서 카드 묶음 위에 붙이는 소제목 */
export const GROUP_TITLES: Record<string, string> = {
  money: '비용', buffer: '여유 시간', style: '고르는 방식', flight: '비행기', bag: '짐', transport: '이동 수단',
  interests: '가고 싶은 곳', pace: '여행 속도', place_budget: '장소 예산',
}

/** 카드를 누른 뒤의 선택: 다시 누르면 풀리고, 같은 group의 다른 카드는 풀린다(multi 카드는 그대로 둔다) */
export function toggleCard(picked: string[], id: string): string[] {
  if (picked.includes(id)) return picked.filter((x) => x !== id)
  const { group, multi } = CARDS.find((c) => c.id === id) ?? {}
  if (multi) return [...picked, id]
  return [...picked.filter((x) => CARDS.find((c) => c.id === x)?.group !== group), id]
}

/** 바꾼 설정만. 꼭 지킬 일정은 순서를 따지지 않는다 */
export function changedOptions(before: Traveler, after: Traveler): [OptionName, unknown][] {
  const norm = (v: unknown) => JSON.stringify(Array.isArray(v) ? [...v].sort() : v)
  return (Object.entries(after) as [OptionName, unknown][]).filter(([k, v]) => norm(v) !== norm(before[k]))
}

/** 고른 카드가 바꾸는 설정만. multi 카드(관심 장소)는 카드 순서대로 한 배열로 합친다 */
export function pickedOptions(picked: string[]): Traveler {
  const cards = CARDS.filter((c) => picked.includes(c.id))
  const options: Traveler = Object.assign({}, ...cards.filter((c) => !c.multi).map((c) => c.set))
  const interests = cards.filter((c) => c.multi).flatMap((c) => c.set.place_interests ?? [])
  if (interests.length) options.place_interests = [...new Set(interests)]
  return options
}

// 돈·결정·여유·변경 순서. 설명은 답한 내용만 말한다
const PERSONALITIES: Record<string, [name: string, line: string]> = {
  '시간·확인·안심·유연': ['꼼꼼한 시간파', '시간이 먼저지만 후보는 직접 봐요. 여유를 두고, 비행기도 바꿀 수 있어요.'],
  '시간·확인·안심·고정': ['계획대로 시간파', '시간을 아끼되 비행기는 그대로. 여유 있게 직접 정해요.'],
  '시간·확인·모험·유연': ['재빠른 승부사', '후보를 직접 보고 빠른 길을 골라요. 빠듯해도, 비행기가 바뀌어도 괜찮아요.'],
  '시간·확인·모험·고정': ['정면 돌파형', '정한 비행기는 지키고, 빠듯해도 빠른 길을 직접 찾아요.'],
  '시간·맡김·안심·유연': ['느긋한 시간파', '고르는 일은 맡기고 시간과 여유를 챙겨요. 비행기도 바꿀 수 있어요.'],
  '시간·맡김·안심·고정': ['든든한 시간파', '고르는 일은 맡겨요. 비행기는 그대로, 시간은 넉넉하게.'],
  '시간·맡김·모험·유연': ['거침없는 직행파', '빠르면 다 좋아요. 고르는 일도, 비행기 변경도 열려 있어요.'],
  '시간·맡김·모험·고정': ['한길 질주형', '비행기는 그대로 두고, 나머지는 맡긴 채 빠르게 가요.'],
  '절약·확인·안심·유연': ['알뜰한 전략가', '비용을 아끼며 후보를 비교해요. 여유가 있다면 비행기도 바꿔요.'],
  '절약·확인·안심·고정': ['빈틈없는 살림꾼', '돈도 일정도 새지 않게. 비행기는 그대로, 여유 있게 직접 정해요.'],
  '절약·확인·모험·유연': ['보물찾기 여행자', '빠듯해도, 비행기가 바뀌어도 좋은 값을 직접 찾아요.'],
  '절약·확인·모험·고정': ['실속 뚝심파', '정한 비행기는 지키고, 빠듯해도 아끼는 길을 직접 골라요.'],
  '절약·맡김·안심·유연': ['여유로운 알뜰파', '아끼면서도 서두르지 않아요. 고르는 일은 맡기고, 비행기도 바꿀 수 있어요.'],
  '절약·맡김·안심·고정': ['한결같은 알뜰파', '비행기는 그대로, 지출은 적게. 고르는 일은 맡기고 여유 있게 가요.'],
  '절약·맡김·모험·유연': ['바람 따라 알뜰파', '돈만 아낄 수 있으면 빠듯해도, 비행기가 바뀌어도 맡겨요.'],
  '절약·맡김·모험·고정': ['소신 있는 알뜰파', '비행기는 그대로, 나머지는 맡겨요. 빠듯해도 아끼는 쪽이 좋아요.'],
}

/** 4축 조합 → 성향. 없는 값은 지금 동작과 같은 기본값(compare·0분·변경 허용)으로 본다 */
export function personality(t: Traveler) {
  const axes = [
    (t.max_extra_cost ?? 0) >= 30000 ? '시간' : '절약',
    t.decide_style === 'pick' ? '맡김' : '확인',
    (t.buffer_min ?? 0) > 0 ? '안심' : '모험',
    // must_keep은 시연 여행에 처음부터 들어 있어(TKT-1) 성향으로 세지 않는다
    t.allow_flight_change === false ? '고정' : '유연',
  ]
  const [name, line] = PERSONALITIES[axes.join('·')]
  return { name, line, axes }
}
