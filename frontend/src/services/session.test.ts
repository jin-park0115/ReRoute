import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const apiUrl = 'https://server.example'
const authUrl = 'https://project.supabase.co'
const identity = (id: string, expiry = 4102444800) => ({
  access_token: 'test-' + id, refresh_token: 'renew-' + id, user: { id }, expires_at: expiry,
})
const result = (body: object, status = 200) => new Response(JSON.stringify(body), { status })
const memory = new Map<string, string>()

beforeEach(() => {
  vi.resetModules()
  memory.clear()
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
  it('첫 요청을 합치고 브라우저를 다시 열면 같은 여행에서 시작한다', async () => {
    const network = vi.fn(async (url: string, init: RequestInit) => {
      if (url === authUrl + '/auth/v1/signup') return result(identity('A'))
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
      authUrl + '/auth/v1/signup', apiUrl + '/reset', apiUrl + '/trip',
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

  it('갱신 실패는 새 익명 계정을 만들지 않고 중단한다', async () => {
    const network = vi.fn()
      .mockResolvedValueOnce(result(identity('A', 1)))
      .mockResolvedValueOnce(result({ error: 'expired' }, 401))
    vi.stubGlobal('fetch', network)
    const { scopeFor, authHeaders } = await import('./session')
    const scope = await scopeFor('S5')
    await expect(authHeaders(scope)).rejects.toThrow()
    expect(network.mock.calls[1][0]).toContain('grant_type=refresh_token')
    expect(network).toHaveBeenCalledTimes(2)
  })

  it('사용자가 바뀌면 이전 여행의 카드와 설정을 전송하지 않는다', async () => {
    const network = vi.fn().mockResolvedValueOnce(result(identity('A')))
      .mockResolvedValueOnce(result(identity('B')))
    vi.stubGlobal('fetch', network)
    const { scopeFor, remember, authHeaders } = await import('./session')
    const a = await scopeFor('S5')
    remember(a, 'trip-A')
    memory.delete('reroute.session.' + authUrl)
    const b = await scopeFor('S5')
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
