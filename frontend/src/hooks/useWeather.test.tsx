// 날씨 추천: 자동 요청·실패·다시 고르기·승인. DOM 시험 도구가 없어 훅만 돌리는 작은 실행기를 쓴다. 서버는 가짜 응답만.
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { beforeEach, expect, it, vi } from 'vitest'
import { WeatherRecommendation } from '../components/common/WeatherRecommendation'
import { WeatherSwitch } from '../components/itinerary/WeatherSwitch'
import { ApiError, confirmCard, getTrip, readWeather, recommendWeather, watchWeather } from '../services/api'
import type { WeatherPanelStatus, WeatherPick, WeatherRecommend } from '../types/records'
import { useWeather, type Weather } from './useWeather'

const host = vi.hoisted(() => ({ slots: [] as any[], i: 0, dirty: false }))
vi.mock('react', async original => {
  const slot = (make: () => any) => {
    const n = host.i++
    return host.slots[n] ??= make()
  }
  return {
    ...await original<typeof import('react')>(),
    useState: (first: unknown) => {
      const s = slot(() => ({ value: first }))
      return [s.value, s.set ??= (v: any) => { s.value = typeof v === 'function' ? v(s.value) : v; host.dirty = true }]
    },
    useRef: (first: unknown) => slot(() => ({ current: first })),
    useCallback: (fn: unknown) => slot(() => ({ fn })).fn,
    useEffect: (run: () => any, deps: unknown[]) => {
      const s = slot(() => ({}))
      if (s.deps && s.deps.every((d: unknown, k: number) => Object.is(d, deps[k]))) return
      s.deps = deps
      s.pending = run
    },
  }
})
vi.mock('../services/api', async original => ({
  ...await original<typeof import('../services/api')>(),
  readWeather: vi.fn(), recommendWeather: vi.fn(), confirmCard: vi.fn(), getTrip: vi.fn(), watchWeather: vi.fn(),
}))

const card: WeatherPick = { card_id: 'C1', kind: 'time', title: '‘해안 산책’을 14:00로 옮기는 걸 추천해요', reasons: ['비가 그쳐요'],
  warnings: ['입장료는 확인하지 못했어요'], place: null, selection: 'agent', expires_at: '2027-05-25T12:00:00+09:00',
  can_apply: true, can_retry: true, apply_label: '14:00로 옮기기' }
const panel = (status: WeatherRecommend['status'], over: Partial<WeatherPick> = {}, trip = 'A', key = 'K1') => ({
  trip_key: trip, areas: [], now: '', history: [], watches: [{ item_id: 'I1', area: '제주', status: 'ok', checked: null, next_check: null,
    peak_pct: 70, advice: { item_id: 'I1' }, recommend: { key, status, card: status === 'ready' ? { ...card, ...over } : null } }],
}) as unknown as WeatherPanelStatus

function mount<T>(render: () => T) {
  host.slots = []
  const out = { current: undefined as T, async settle() {
    for (let n = 0; n < 20; n++) {
      if (host.dirty) {
        host.dirty = false
        host.i = 0
        out.current = render()
        for (const s of host.slots) if (s.pending) {
          s.clean?.()
          const run = s.pending
          s.pending = undefined
          s.clean = run()
        }
      }
      await Promise.resolve()
    }
  } }
  host.dirty = true
  return out
}
const hook = () => mount(() => useWeather())
/** 카드와 훅을 함께 그린다. 버튼은 화면 글자로 찾아 누른다 */
function screen(onTrip = vi.fn()) {
  const view = mount(() => {
    const weather: Weather = useWeather()
    const watch = weather.data?.watches[0]
    return { weather, tree: WeatherRecommendation({ watch: watch ?? panel('none').watches[0], weather, onTrip }) }
  })
  const all = (node: ReactNode): ReactElement<any>[] => Array.isArray(node) ? node.flatMap(all)
    : isValidElement<{ children?: ReactNode }>(node) ? [node, ...all(node.props.children)] : []
  const text = (node: ReactNode): string => Array.isArray(node) ? node.map(text).join('')
    : isValidElement<{ children?: ReactNode }>(node) ? text(node.props.children) : typeof node === 'string' ? node : ''
  return { settle: view.settle, tree: () => view.current.tree, onTrip, weather: () => view.current.weather, text: () => text(view.current.tree),
    find: (type: string) => all(view.current.tree).find(e => e.type === type)!,
    button: (label: string) => all(view.current.tree).find(e => e.type === 'button' && text(e) === label) }
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.stubGlobal('window', { setTimeout: vi.fn(), clearTimeout: vi.fn() })
})

it('추천이 필요하면 같은 key에 한 번만 자동으로 묻고 pending이면 2.5초 뒤 다시 읽는다', async () => {
  vi.mocked(recommendWeather).mockResolvedValue(panel('pending'))
  const h = hook()
  await h.settle()
  h.current.syncWeather(panel('needed'))
  await h.settle()
  expect(recommendWeather).toHaveBeenCalledExactlyOnceWith(
    { trip_key: 'A', item_id: 'I1', key: 'K1', action: 'initial', feedback: undefined })
  expect(vi.mocked(window.setTimeout).mock.lastCall?.[1]).toBe(2500)
  h.current.syncWeather(panel('needed'))
  await h.settle()
  expect(recommendWeather).toHaveBeenCalledTimes(1)
  h.current.syncWeather(panel('needed', {}, 'A', 'K2'))
  await h.settle()
  expect(recommendWeather).toHaveBeenCalledTimes(2)
})

it('자동 요청이 실패하면 반복하지 않고 [다시 확인하기]로만 여행을 다시 읽어 보낸다', async () => {
  vi.mocked(recommendWeather).mockRejectedValue(new ApiError(412, '여행이 바뀌었어요.'))
  vi.mocked(readWeather).mockResolvedValue(panel('needed'))
  vi.mocked(getTrip).mockResolvedValue({ weather: panel('needed') } as never)
  const s = screen()
  await s.settle()
  s.weather().syncWeather(panel('needed'))
  await s.settle()
  expect(recommendWeather).toHaveBeenCalledTimes(1)
  expect(readWeather).toHaveBeenCalledTimes(1)
  expect(s.text()).toContain('여행이 바뀌었어요.')
  vi.mocked(recommendWeather).mockResolvedValue(panel('ready'))
  s.button('다시 확인하기')!.props.onClick()
  await s.settle()
  expect(s.onTrip).toHaveBeenCalledTimes(1)
  expect(recommendWeather).toHaveBeenCalledTimes(2)
  expect(s.text()).toContain(card.title)
  expect(s.text()).toContain('루티 추천')
})

it('[다른 걸로]는 적은 이유와 함께 다시 고르고, 기다리는 동안 비교 중이라고 알린다', async () => {
  const s = screen()
  await s.settle()
  s.weather().syncWeather(panel('ready'))
  await s.settle()
  s.button('다른 걸로')!.props.onClick()
  await s.settle()
  expect(s.find('input').props.maxLength).toBe(200)
  s.find('input').props.onChange({ target: { value: ' 박물관은 별로야 ' } })
  await s.settle()
  vi.mocked(recommendWeather).mockReturnValue(new Promise(() => {}))
  s.find('form').props.onSubmit({ preventDefault: vi.fn() })
  await s.settle()
  expect(recommendWeather).toHaveBeenCalledExactlyOnceWith(
    { trip_key: 'A', item_id: 'I1', key: 'K1', action: 'retry', feedback: '박물관은 별로야', card_id: 'C1' })
  expect(s.text()).toContain('비교하고 있어요')
})

it('승인하면 카드를 확정하고 새 여행을 넘기며, 409면 이유를 보이고 여행을 다시 읽는다', async () => {
  const trip = { weather: panel('expired') }
  vi.mocked(confirmCard).mockResolvedValueOnce({ reply: '바꿨어요.', held: false, trip } as never)
    .mockResolvedValueOnce({ reply: '예보가 바뀌었어요.', held: true } as never)
  vi.mocked(getTrip).mockResolvedValue(trip as never)
  const s = screen()
  await s.settle()
  s.weather().syncWeather(panel('ready'))
  await s.settle()
  s.button('14:00로 옮기기')!.props.onClick()
  await s.settle()
  expect(confirmCard).toHaveBeenCalledWith('C1', true)
  expect(s.onTrip).toHaveBeenCalledExactlyOnceWith(trip)
  expect(getTrip).not.toHaveBeenCalled()
  s.button('14:00로 옮기기')!.props.onClick()
  await s.settle()
  expect(s.text()).toContain('예보가 바뀌었어요.')
  expect(getTrip).toHaveBeenCalledTimes(1)
})

it('승인 응답이 늦게 왔을 때 다른 여행이 열려 있으면 덮지 않는다', async () => {
  vi.mocked(confirmCard).mockResolvedValue({ reply: '바꿨어요.', held: false, trip: { instance_id: 'A' } } as never)
  const s = screen()
  await s.settle()
  s.weather().syncWeather(panel('ready'))
  await s.settle()
  s.button('14:00로 옮기기')!.props.onClick()
  await s.settle()
  expect(confirmCard).toHaveBeenCalledOnce()
  expect(s.onTrip).not.toHaveBeenCalled()
})

it('그대로 두는 추천에는 적용 버튼이 없고 [알겠어요]를 누르면 카드를 숨긴다', async () => {
  vi.mocked(recommendWeather).mockResolvedValue(panel('dismissed'))
  const s = screen()
  await s.settle()
  s.weather().syncWeather(panel('ready', { kind: 'keep', can_apply: false, can_retry: false, selection: 'safety' }))
  await s.settle()
  expect(s.text()).toContain('안전 우선')
  expect(s.button('14:00로 옮기기')).toBeUndefined()
  expect(s.button('다른 걸로')).toBeUndefined()
  s.button('알겠어요')!.props.onClick()
  await s.settle()
  expect(vi.mocked(recommendWeather).mock.lastCall?.[0].action).toBe('dismiss')
  expect(s.tree()).toBeNull()
})

it('여행을 바꾼 뒤 늦게 온 추천은 버린다', async () => {
  let answer!: (d: WeatherPanelStatus) => void
  vi.mocked(recommendWeather).mockReturnValueOnce(new Promise(done => { answer = done }))
  const h = hook()
  await h.settle()
  h.current.syncWeather(panel('needed'))
  await h.settle()
  const other = panel('dismissed', {}, 'B')
  h.current.syncWeather(other)
  await h.settle()
  answer(panel('ready'))
  await h.settle()
  expect(h.current.data).toBe(other)
})

it('이름으로 야외인지 모르는 일정을 내 일정에서 켜고, 끄고, 다시 켠다', async () => {
  const state = (on: boolean) => ({ trip_key: 'A', areas: ['서귀포', '부산'], now: '', history: [],
    watches: on ? [{ item_id: 'I1', area: '서귀포', status: 'waiting', checked: null, next_check: null, peak_pct: null, advice: null }] : [],
    off: on ? [] : [{ item_id: 'I1', area: '서귀포', ask: false }] }) as WeatherPanelStatus
  vi.mocked(watchWeather).mockImplementation(async action => state(action === 'start'))
  const onDone = vi.fn()
  const view = mount(() => {
    const weather = useWeather()
    return { weather, tree: WeatherSwitch({ id: 'I1', name: '친구와 약속', weather, onClose: vi.fn(), onDone }) }
  })
  const all = (node: ReactNode): ReactElement<any>[] => Array.isArray(node) ? node.flatMap(all)
    : !isValidElement<{ children?: ReactNode }>(node) ? [] : typeof node.type === 'function' ? all((node.type as (p: unknown) => ReactNode)(node.props))
      : [node, ...all(node.props.children)]
  const find = (type: string, label?: string) => all(view.current.tree).find(e => e.type === type && (!label || e.props.children === label))
  await view.settle()
  view.current.weather.syncWeather(state(false), true)
  await view.settle()
  const turnOn = async () => {
    const area = find('select')!.props.defaultValue // 서버가 아는 지역은 미리 골라 둔다
    find('form')!.props.onSubmit({ preventDefault() {}, currentTarget: { elements: { namedItem: () => ({ value: area }) } } })
    await view.settle()
  }
  await turnOn()
  expect(watchWeather).toHaveBeenLastCalledWith('start', 'I1', '서귀포', 'A')
  expect(find('form')).toBeUndefined()
  find('button', '감지 중지')!.props.onClick()
  await view.settle()
  expect(watchWeather).toHaveBeenLastCalledWith('stop', 'I1', '', 'A')
  await turnOn()
  expect(find('button', '감지 중지')).toBeDefined()
  expect(onDone).toHaveBeenCalledTimes(3)
})
