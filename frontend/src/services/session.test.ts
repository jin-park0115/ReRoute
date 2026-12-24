import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const apiUrl = 'https://server.example'
const authUrl = 'https://project.supabase.co'
const identity = (id: string, expiry = 4102444800) => ({
  access_token: 'test-' + id, refresh_token: 'renew-' + id, user: { id, email: id + '@example.test', is_anonymous: false, app_metadata: { provider: 'google' } }, expires_at: expiry,
})
const result = (body: object, status = 200) => new Response(JSON.stringify(body), { status })
const memory = new Map<string, string>()

beforeEach(() => {
  vi.resetModules()
  memory.clear()
  memory.set('reroute.google.' + authUrl, JSON.stringify(identity('A', 1)))
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => memory.set(k, v),
  })
  vi.stubGlobal('navigator', {})
  vi.stubEnv('VITE_SUPABASE_URL', authUrl)
  vi.stubEnv('VITE_SUPABASE_PUBLISHABLE_KEY', 'sb_publishable_test')
  vi.stubEnv('VITE_API_URL', apiUrl)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})

describe('개인 여행 세션', () => {
  it('Slack 조회는 일정 승인 버전을 확인하거나 덮어쓰지 않는다', async () => {
    const trip = { instance_id: 'mine', scenario_id: 'S1' }
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(new Response(JSON.stringify(trip), { headers: { 'X-Trip-Revision': '2' } }))
      .mockResolvedValueOnce(new Response('{"plans":[]}', { headers: { 'X-Trip-Revision': '3' } }))
      .mockResolvedValueOnce(result(trip))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await api.getTrip()
    await api.getSlackWatch()
    await api.saveOptions({ buffer_min: 15 })
    expect(network.mock.calls[2][1].headers['X-Trip-Revision']).toBeUndefined()
    expect(network.mock.calls[3][1].headers['X-Trip-Revision']).toBe('2')
  })

  it('온보딩에서 고른 값을 공통 취향 버전 없이 한 요청으로 보내고 여행 변경은 분리한다', async () => {
    const trip = { instance_id: 'mine', scenario_id: 'S1', shared_revision: 3 }
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result(trip)).mockResolvedValueOnce(result(trip))
      .mockResolvedValueOnce(result(trip)).mockResolvedValueOnce(result(trip))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await api.getTrip()
    const options = { buffer_min: 0, allow_flight_change: false, preferred_transport: 'taxi' as const }
    await api.finishOnboarding(options)
    await api.saveOptions({ buffer_min: 15 })
    await api.followCommon('buffer_min')
    expect(network.mock.calls[2][0]).toBe(apiUrl + '/onboarding/done')
    expect(JSON.parse(network.mock.calls[2][1].body)).toEqual({ options })
    expect(network.mock.calls[3][0]).toBe(apiUrl + '/options')
    expect(JSON.parse(network.mock.calls[3][1].body)).toEqual({ buffer_min: 15 })
    expect(network.mock.calls[4][0]).toBe(apiUrl + '/options/buffer_min')
    expect(network.mock.calls[4][1].method).toBe('DELETE')
  })

  it('여행 전환 뒤 이전 채팅창의 전송을 차단하고 선택한 여행 ID와 버전만 보낸다', async () => {
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => memory.get(k) ?? null,
      setItem: (k: string, v: string) => memory.set(k, v),
      removeItem: (k: string) => memory.delete(k),
    })
    const japan = { instance_id: 'japan', scenario_id: 'custom' }
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result({ instance_id: 'jeju', scenario_id: 'S1' }))
      .mockResolvedValueOnce(new Response(JSON.stringify(japan), { headers: { 'X-Trip-Revision': '3' } }))
      .mockResolvedValueOnce(result({ trip: japan, reply: '확인' }))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await api.getTrip()
    await api.chooseTrip({ id: 'japan', label: '일본', scenario_id: 'custom', finished_at: null })
    expect(() => api.sendChat('제주', 'old', 'jeju')).toThrow()
    await api.sendChat('일본 일정', 'new', 'japan')
    expect(network).toHaveBeenCalledTimes(4)
    expect(network.mock.calls[3][1].headers).toMatchObject({ 'X-Trip-Id': 'japan', 'X-Trip-Revision': '3' })
    expect(JSON.parse(network.mock.calls[3][1].body)).toEqual({ text: '일본 일정', request_id: 'new' })
  })

  it('새 여행은 이름과 기간을 함께 보내고, 기간 없이 만들면 지난 여행의 기간을 지운다', async () => {
    const store = {
      getItem: (k: string) => memory.get(k) ?? null,
      setItem: (k: string, v: string) => memory.set(k, v),
      removeItem: (k: string) => memory.delete(k),
    }
    vi.stubGlobal('sessionStorage', store)
    vi.stubGlobal('localStorage', store)
    const made = (id: string) => result({ instance_id: id, scenario_id: 'custom' })
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result({ instance_id: 'jeju', scenario_id: 'S1' })).mockResolvedValueOnce(made('busan')).mockResolvedValueOnce(made('gangneung'))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    const { loadPeriod } = await import('./tripPeriod')
    const period = { start: '2027-01-15', end: '2027-01-17' }
    await api.getTrip()
    await api.chooseTrip('부산', period)
    expect(network.mock.calls[2][0]).toBe(apiUrl + '/trips')
    expect(JSON.parse(network.mock.calls[2][1].body)).toEqual({ title: '부산', ...period })
    expect(loadPeriod()).toEqual(period)
    await api.chooseTrip('강릉')
    expect(JSON.parse(network.mock.calls[3][1].body)).toEqual({ title: '강릉' })
    expect(loadPeriod()).toBeNull()
  })

  it('여행을 삭제하면 남은 진행 중 여행을 열고 삭제한 여행은 다시 찾지 않는다', async () => {
    const store = {
      getItem: (k: string) => memory.get(k) ?? null,
      setItem: (k: string, v: string) => memory.set(k, v),
      removeItem: (k: string) => memory.delete(k),
    }
    vi.stubGlobal('sessionStorage', store)
    vi.stubGlobal('localStorage', store)
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result({ instance_id: 'jeju', scenario_id: 'S1' }))
      .mockResolvedValueOnce(result({ deleted: true }))
      .mockResolvedValueOnce(result([{ id: 'japan', scenario_id: 'custom', finished_at: null }]))
      .mockResolvedValueOnce(result({ instance_id: 'japan', scenario_id: 'custom' }))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await api.getTrip()
    const row = (id: string, scenario_id: string) => ({ id, scenario_id, label: id, finished_at: null })
    expect((await api.deleteTrip(row('jeju', 'S1')))?.instance_id).toBe('japan')
    expect(network.mock.calls[2][0]).toBe(apiUrl + '/trip')
    expect(network.mock.calls[2][1]).toMatchObject({ method: 'DELETE', headers: { 'X-Trip-Id': 'jeju' } })
    expect(network.mock.calls[4][1].headers['X-Trip-Id']).toBe('japan')
    expect([...memory.values()]).not.toContain('jeju')
    // 보고 있지 않은 여행을 지우면 지금 여행은 그대로 둔다
    network.mockResolvedValueOnce(result({ deleted: true }))
    expect(await api.deleteTrip(row('busan', 'custom'))).toBeNull()
    expect(network.mock.calls[5][1].headers['X-Trip-Id']).toBe('busan')
    expect(network).toHaveBeenCalledTimes(6)
    expect(api.isOpenTrip({ instance_id: 'japan' })).toBe(true)
  })

  it('예약 확인은 여행별 선택을 읽고 서버 장애 시 예제 목록을 노출하지 않는다', async () => {
    const bookings = { cards: [{ id: 'example', status: 'check' }], picked: ['example'] }
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result({ instance_id: 'mine', scenario_id: 'S1', onboarded: true }))
      .mockResolvedValueOnce(result(bookings))
      .mockResolvedValueOnce(result({ detail: '저장소 오류' }, 503))
    vi.stubGlobal('fetch', network)
    const { getBookings } = await import('./api')
    expect(await getBookings()).toEqual(bookings)
    expect(network.mock.calls[2][0]).toBe(apiUrl + '/bookings')
    expect(network.mock.calls[2][1].headers).toMatchObject({ Authorization: 'Bearer test-A', 'X-Trip-Id': 'mine' })
    await expect(getBookings()).rejects.toMatchObject({ status: 503 })
    expect(network).toHaveBeenCalledTimes(4)
  })

  it('예약 여행을 시연으로 초기화하면 이전 감지 대상 ID를 함께 보낸다', async () => {
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => memory.get(k) ?? null,
      setItem: (k: string, v: string) => memory.set(k, v),
      removeItem: (k: string) => memory.delete(k),
    })
    const example = { instance_id: 'demo', scenario_id: 'S1' }
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result(example))
      .mockResolvedValueOnce(result({ instance_id: 'booking', scenario_id: 'custom' }))
      .mockResolvedValueOnce(result(example))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await api.getTrip()
    await api.createTrip({ hotel: {} })
    await api.resetTrip('S1')
    const [url, init] = network.mock.calls[3]
    expect(url).toBe(apiUrl + '/reset')
    expect(init.headers['X-Trip-Id']).toBe('demo')
    expect(JSON.parse(init.body)).toEqual({ scenario_id: 'S1', previous_trip_id: 'booking' })
    expect(memory.has('reroute.active.custom.' + apiUrl)).toBe(false)
  })

  it.each(['getTrip', 'resetTrip'] as const)('기기에 적어 둔 예제 여행이 없어졌으면 %s가 새 예제를 연다', async (open) => {
    const key = 'reroute.google.' + authUrl + '.A.S1'
    memory.set(key, 'gone')
    const example = { instance_id: 'fresh', scenario_id: 'S1' }
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result({ detail: '삭제한 여행이에요.' }, 404))
      .mockResolvedValueOnce(result(example))
    vi.stubGlobal('fetch', network)
    vi.stubGlobal('localStorage', { ...localStorage, removeItem: (k: string) => memory.delete(k) })
    const api = await import('./api')
    expect(await api[open]('S1')).toEqual(example)
    expect(network.mock.calls[1][1].headers['X-Trip-Id']).toBe('gone')
    expect(network.mock.calls[2][0]).toBe(apiUrl + '/reset')
    expect(network.mock.calls[2][1].headers).not.toHaveProperty('X-Trip-Id')
    expect(memory.get(key)).toBe('fresh')
  })

  it('첫 요청을 합치고 브라우저를 다시 열면 같은 여행에서 시작한다', async () => {
    const network = vi.fn(async (url: string, init: RequestInit) => {
      if (url === authUrl + '/auth/v1/token?grant_type=refresh_token') return result(identity('A'))
      const headers = new Headers(init.headers)
      expect(headers.get('Authorization')).toBe('Bearer test-A')
      expect(headers.get('X-Trip-Id')).toBe(url.endsWith('/reset') ? null : 'trip-A')
      expect(url).not.toContain('test-A')
      return result({ instance_id: 'trip-A', scenario_id: 'S5' })
    })
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await Promise.all([api.getTrip('S5'), api.getTrip('S5')])
    vi.resetModules()
    await (await import('./api')).getTrip('S5')
    expect(network.mock.calls.map(([url]) => url)).toEqual([
      authUrl + '/auth/v1/token?grant_type=refresh_token', apiUrl + '/reset', apiUrl + '/trip',
    ])
  })

  it('두 탭이 동시에 처음 열어도 한 여행만 만들고 새로고침 뒤 같은 ID를 쓴다', async () => {
    // 두 탭은 로그인과 여행 저장소, 이름별 잠금만 공유한다.
    const queues = new Map<string, Promise<unknown>>()
    const request = (key: string, fn: () => Promise<unknown>) => {
      const next = (queues.get(key) ?? Promise.resolve()).then(fn, fn)
      queues.set(key, next)
      return next
    }
    vi.stubGlobal('navigator', { locks: { request } })
    const first = await import('./api')
    vi.resetModules()
    const second = await import('./api')
    let created = 0
    const network = vi.fn(async (url: string, init: RequestInit) => {
      if (url.endsWith('/token?grant_type=refresh_token')) return result(identity('A'))
      const id = new Headers(init.headers).get('X-Trip-Id')
      if (url.endsWith('/reset')) {
        const instance_id = 'trip-' + ++created
        // 두 탭이 첫 여행을 조회할 때까지 첫 생성 응답을 한 턴 늦춘다.
        await new Promise<void>((resolve) => setTimeout(resolve, 0))
        return result({ instance_id, scenario_id: 'S5' })
      }
      expect(id).toBe('trip-1')
      return result({ instance_id: id, scenario_id: 'S5' })
    })
    vi.stubGlobal('fetch', network)
    const trips = await Promise.all([first.getTrip('S5'), second.getTrip('S5')])
    expect(trips.map((t) => t.instance_id)).toEqual(['trip-1', 'trip-1'])
    vi.resetModules()
    expect((await (await import('./api')).getTrip('S5')).instance_id).toBe('trip-1')
    expect(network.mock.calls.map(([url]) => url)).toEqual([
      authUrl + '/auth/v1/token?grant_type=refresh_token', apiUrl + '/reset', apiUrl + '/trip', apiUrl + '/trip',
    ])
  })

  it('예약으로 만든 여행은 새 ID를 사용하고 같은 탭에서 다시 열린다', async () => {
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => memory.get(k) ?? null,
      setItem: (k: string, v: string) => memory.set(k, v),
      removeItem: (k: string) => memory.delete(k),
    })
    const custom = { instance_id: 'new', scenario_id: 'custom' }
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result({ instance_id: 'old', scenario_id: 'S1' }))
      .mockResolvedValueOnce(result(custom)).mockResolvedValueOnce(result(custom))
      .mockResolvedValueOnce(result({ detail: '만료' }, 410))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await api.getTrip()
    await api.createTrip({ hotel: {} })
    vi.resetModules()
    const resumed = await import('./api')
    expect(await resumed.getTrip()).toEqual(custom)
    expect(network.mock.calls[2][1].headers['X-Trip-Id']).toBe('old')
    expect(network.mock.calls[3][1].headers['X-Trip-Id']).toBe('new')
    await expect(resumed.getTrip()).rejects.toMatchObject({ status: 410 })
    await expect(resumed.clearMemory()).rejects.toMatchObject({ status: 412 })
  })

  it('이전 예약을 다시 선택할 때만 해당 여행을 조회하고 생성에 성공해야 전환한다', async () => {
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => memory.get(k) ?? null,
      setItem: (k: string, v: string) => memory.set(k, v),
    })
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result({ instance_id: 'current', scenario_id: 'S1' }))
      .mockResolvedValueOnce(result({ cards: [], picked: [] }))
      .mockResolvedValueOnce(result({ detail: '선택 확인' }, 422))
      .mockResolvedValueOnce(result({ instance_id: 'current', scenario_id: 'S1' }))
      .mockResolvedValueOnce(result({ instance_id: 'fresh', scenario_id: 'custom' }))
      .mockResolvedValueOnce(result({ instance_id: 'fresh', scenario_id: 'custom' }))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await api.getTrip()
    await api.getBookings('legacy')
    await expect(api.createTrip({}, 'legacy')).rejects.toMatchObject({ status: 422 })
    expect((await api.getTrip()).instance_id).toBe('current')
    await api.createTrip({ hotel: {} }, 'legacy')
    expect((await api.getTrip()).instance_id).toBe('fresh')
    expect(network.mock.calls.slice(2).map(([, init]) => init.headers['X-Trip-Id']))
      .toEqual(['legacy', 'legacy', 'current', 'legacy', 'fresh'])
  })

  it('갱신 실패는 새 익명 계정을 만들지 않고 중단한다', async () => {
    const network = vi.fn()
      .mockResolvedValueOnce(result(identity('A', 1)))
      .mockResolvedValueOnce(result({ error: 'expired' }, 401))
    vi.stubGlobal('fetch', network)
    const { withTripScope, authHeaders } = await import('./session')
    const scope = await withTripScope('S5', async (scope) => scope)
    await expect(authHeaders(scope)).rejects.toThrow()
    expect(network.mock.calls[1][0]).toContain('grant_type=refresh_token')
    expect(network).toHaveBeenCalledTimes(2)
  })

  it('사용자가 바뀌면 이전 여행의 카드와 설정을 전송하지 않는다', async () => {
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result(identity('B')))
    vi.stubGlobal('fetch', network)
    const { withTripScope, remember, authHeaders } = await import('./session')
    const a = await withTripScope('S5', async (scope) => scope)
    remember(a, 'trip-A')
    memory.set('reroute.google.' + authUrl, JSON.stringify(identity('B', 1)))
    const b = await withTripScope('S5', async (scope) => scope)
    expect(b.id).toBeUndefined()
    await expect(authHeaders(a)).rejects.toThrow()
  })

  it('저장 실패를 거절 처리 성공으로 표시하지 않는다', async () => {
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result({ instance_id: 'trip-A', scenario_id: 'S5' }))
      .mockResolvedValueOnce(result({ detail: '저장 실패' }, 503))
    vi.stubGlobal('fetch', network)
    const { getTrip, clearMemory } = await import('./api')
    await getTrip('S5')
    await expect(clearMemory()).rejects.toMatchObject({ status: 503 })
    expect(network.mock.calls[2][1].method).toBe('DELETE')
  })
})


describe('개인 여행 위치 검색', () => {
  beforeEach(() => {
    memory.set('reroute.google.' + authUrl, JSON.stringify(identity('A')))
    memory.set('reroute.active.custom.' + apiUrl, JSON.stringify({ owner: 'A', scenario: 'custom', id: 'jeju' }))
    vi.stubGlobal('sessionStorage', {
      getItem: (k: string) => memory.get(k) ?? null,
      setItem: (k: string, value: string) => memory.set(k, value),
    })
  })

  it('검색에는 여행과 일정 ID만 보내고 조회로 여행 버전을 변경하지 않는다', async () => {
    const network = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ locations: {} }),
      { headers: { 'X-Trip-Revision': '2' } })).mockResolvedValueOnce(result({ locations: {} }))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    await expect(api.locateItems('other', ['A'])).rejects.toMatchObject({ status: 412 })
    await api.locateItems('jeju', ['A'])
    await api.locateItems('jeju', ['B'])
    expect(network.mock.calls.map(([url]) => url)).toEqual([apiUrl + '/trip/locations', apiUrl + '/trip/locations'])
    expect(JSON.parse(network.mock.calls[0][1].body)).toEqual({ item_ids: ['A'] })
    expect(network.mock.calls[1][1].headers['X-Trip-Id']).toBe('jeju')
    expect(network.mock.calls[1][1].headers['X-Trip-Revision']).toBeUndefined()
  })

  it('해외 검색어의 특수문자를 Google 지도 링크의 검색어 한 개에만 넣는다', async () => {
    const { googleMapsUrl } = await import('../components/itinerary/MapLocations')
    const q = '도쿄 A&B #2'
    const url = new URL(googleMapsUrl(q))
    expect(url.origin + url.pathname).toBe('https://www.google.com/maps/search/')
    expect(url.searchParams.get('query')).toBe(q)
    expect(url.searchParams.get('api')).toBe('1')
  })

  it('여행을 바꾸기 전 요청한 지도 결과는 나중에 와도 화면에 반영하지 않는다', async () => {
    let finish!: (r: Response) => void
    const pending = new Promise<Response>(resolve => { finish = resolve })
    const network = vi.fn().mockReturnValueOnce(pending)
      .mockResolvedValueOnce(result({ instance_id: 'tokyo', scenario_id: 'custom' }))
    vi.stubGlobal('fetch', network)
    const api = await import('./api')
    const first = api.locateItems('jeju', ['A'])
    await api.chooseTrip({ id: 'tokyo', scenario_id: 'custom', label: '도쿄', finished_at: null })
    finish(result({ trip: { instance_id: 'jeju' } }))
    await expect(first).rejects.toMatchObject({ status: 412 })
  })
})
