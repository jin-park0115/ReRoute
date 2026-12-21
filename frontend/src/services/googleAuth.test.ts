import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const auth = 'https://project.supabase.co'
const backend = 'https://api.example'
const origin = 'http://localhost:5173'
const storage = 'reroute.google.' + auth
const active = 'reroute.active.custom.' + backend
const tokens = (id: string, guest = false) => ({
  access_token: 'access-' + id, refresh_token: 'refresh-' + id, expires_in: 3600,
  expires_at: Math.floor(Date.now() / 1000) + 3600, provider_token: 'do-not-save',
  user: { id, app_metadata: { provider: guest ? 'anonymous' : 'google' }, is_anonymous: guest, email: guest ? '' : id + '@example.test' },
})
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const network = vi.fn()
const opened = () => json({ expires_at: Date.now() + 55 * 60_000 }) // 서버 Gmail 세션 응답
function store() {
  const map = new Map<string, string>()
  return {
    getItem: (k: string) => map.get(k) ?? null, setItem: (k: string, v: string) => map.set(k, v),
    removeItem: (k: string) => map.delete(k),
  }
}

beforeEach(() => {
  vi.resetModules()
  network.mockReset()
  vi.stubGlobal('localStorage', store())
  vi.stubGlobal('sessionStorage', store())
  vi.stubGlobal('navigator', {})
  vi.stubGlobal('location', new URL(origin + '/?code=test-code'))
  vi.stubGlobal('history', { replaceState: vi.fn() })
  vi.stubEnv('VITE_SUPABASE_URL', auth)
  vi.stubEnv('VITE_SUPABASE_PUBLISHABLE_KEY', 'sb_publishable_test')
  vi.stubEnv('VITE_API_URL', backend)
  vi.stubGlobal('fetch', network)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.unstubAllEnvs()
})

describe('개인 Gmail 동의', () => {
  it('로그인 전에는 Gmail 요청을 만들거나 이전 버전의 동시 연결을 완료하지 않는다', async () => {
    const { googleRedirect, completeGoogle } = await import('./googleAuth')
    await expect(googleRedirect(origin, true)).rejects.toThrow('먼저 Google')
    expect(sessionStorage.getItem(storage + '.google.flow')).toBeNull()
    const pending = JSON.stringify({ verifier: 'old', started: Date.now(), gmail: true })
    await expect(completeGoogle({ pending, code: 'old', error: null })).rejects.toThrow('먼저 Google')
    expect(network).not.toHaveBeenCalled()
    expect(localStorage.getItem(storage)).toBeNull()
  })

  it.each(['취소', '토큰 없음'])('Gmail 동의 실패(%s)에도 기존 로그인과 여행 선택을 유지한다', async reason => {
    const { googleRedirect, gmailExpiresAt, resumeBookings } = await import('./googleAuth')
    const { startAccount } = await import('../pages/AccountPage')
    const previous = JSON.stringify(tokens('A'))
    localStorage.setItem(storage, previous)
    sessionStorage.setItem(active, JSON.stringify({ owner: 'A', scenario: 'custom', id: 'trip-A' }))
    await googleRedirect(origin, true)
    if (reason === '취소') location.search = '?error=access_denied'
    else network.mockResolvedValueOnce(json({ ...tokens('A'), provider_token: undefined }))
    expect((await startAccount())?.message).toContain('메일 연결 없이도')
    expect(localStorage.getItem(storage)).toBe(previous)
    expect(JSON.parse(sessionStorage.getItem(active)!).id).toBe('trip-A')
    expect(gmailExpiresAt()).toBe(0)
    expect(resumeBookings()).toBeFalsy()
    expect(network).toHaveBeenCalledTimes(reason === '취소' ? 0 : 1)
  })

  it('동의한 토큰은 서버 세션에 한 번 넘기고 브라우저에는 남기지 않는다', async () => {
    const { googleRedirect, takeCallback, completeGoogle, gmailExpiresAt } = await import('./googleAuth')
    await googleRedirect(origin)
    network.mockResolvedValueOnce(json(tokens('A')))
    await completeGoogle(takeCallback()!)
    expect(gmailExpiresAt()).toBe(0)
    expect(network).toHaveBeenCalledTimes(1) // 로그인만 하면 Gmail 세션을 만들지 않는다
    const url = new URL(await googleRedirect(origin, true))
    expect(url.searchParams.get('login_hint')).toBe('A@example.test')
    expect(url.searchParams.get('scopes')).toContain('https://www.googleapis.com/auth/gmail.readonly')
    network.mockResolvedValueOnce(json(tokens('A'))).mockResolvedValueOnce(opened())
    await completeGoogle(takeCallback()!)
    const [endpoint, req] = network.mock.calls[2]
    expect(endpoint).toBe(backend + '/gmail/session')
    expect(req.method).toBe('POST')
    expect(JSON.parse(req.body)).toEqual({ token: 'do-not-save' })
    expect(req.headers.Authorization).toBe('Bearer access-A')
    expect(localStorage.getItem(storage)).not.toContain('do-not-save')
    expect(sessionStorage.getItem(storage + '.google.flow')).toBeNull()
    expect(gmailExpiresAt()).toBeGreaterThan(Date.now())
  })

  it('새로고침 뒤 같은 계정의 서버 Gmail 세션을 이어 받고 끝난 세션은 무시한다', async () => {
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    const until = Date.now() + 30 * 60_000
    network.mockResolvedValueOnce(json({ expires_at: until }))
    const a = await import('./googleAuth')
    await a.loadGmail()
    expect(network.mock.calls[0][0]).toBe(backend + '/gmail/session')
    expect(network.mock.calls[0][1].method).toBe('GET')
    expect(a.gmailExpiresAt()).toBe(until)
    localStorage.setItem(storage, JSON.stringify(tokens('B')))
    expect(a.gmailExpiresAt()).toBe(0) // 다른 계정이면 쓰지 않는다
    network.mockResolvedValueOnce(json({ expires_at: 0 }))
    await a.loadGmail()
    expect(a.gmailExpiresAt()).toBe(0)
  })

  it('여행 기간은 계정별로 유지하고 조회에는 해당 Google 토큰과 Supabase 인증을 함께 쓴다', async () => {
    const { googleRedirect, completeGoogle, takeCallback } = await import('./googleAuth')
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    await googleRedirect(origin, true)
    network.mockResolvedValueOnce(json(tokens('A'))).mockResolvedValueOnce(opened())
    await completeGoogle(takeCallback()!)
    const { savePeriod, loadPeriod } = await import('./tripPeriod')
    savePeriod({ start: '2027-01-14', end: '2027-01-16' })
    sessionStorage.setItem(active, JSON.stringify({ owner: 'A', scenario: 'custom', id: 'trip-A' }))
    const { getBookings } = await import('./api')
    network.mockResolvedValueOnce(json({ cards: [] }))
    await getBookings()
    const [url, req] = network.mock.calls[2]
    expect(url).toBe(backend + '/bookings?start=2027-01-14&end=2027-01-16')
    expect(req.headers).toMatchObject({ 'X-Trip-Id': 'trip-A', Authorization: 'Bearer access-A' })
    expect(JSON.stringify(req)).not.toContain('do-not-save') // Gmail 토큰은 쿠키 세션으로만
    localStorage.setItem(storage, JSON.stringify(tokens('B')))
    expect(loadPeriod()).toBeNull()
  })

  it('이전 예약 다시 선택 중 동의해도 원래 여행을 해당 계정에서만 이어간다', async () => {
    const a = await import('./googleAuth')
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    await a.googleRedirect(origin, true, 'bookings', 'legacy')
    network.mockResolvedValueOnce(json(tokens('A'))).mockResolvedValueOnce(opened())
    await a.completeGoogle(a.takeCallback()!)
    expect(a.resumeLegacyId()).toBe('legacy')
    localStorage.setItem(storage, JSON.stringify(tokens('B')))
    expect(a.resumeLegacyId()).toBeUndefined()
  })

  it.each(['감시 재연결', '권한 거부'] as const)('예약 화면을 열기 전에 기존 여행 조회에서 %s 응답이 와도 복귀 대상을 보존한다', async reason => {
    const a = await import('./googleAuth')
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    sessionStorage.setItem(active, JSON.stringify({ owner: 'A', scenario: 'custom', id: 'trip-A' }))
    await a.googleRedirect(origin, true, 'bookings', 'legacy')
    network.mockResolvedValueOnce(json(tokens('A'))).mockResolvedValueOnce(opened())
    const { startAccount } = await import('../pages/AccountPage')
    expect(await startAccount()).toBeNull()
    const { getTrip } = await import('./api')
    if (reason === '권한 거부') {
      network.mockResolvedValueOnce(json({ detail: '권한 부족' }, 403))
      await expect(getTrip()).rejects.toMatchObject({ status: 403 })
    } else {
      network.mockResolvedValueOnce(json({
        scenario_id: 'custom', instance_id: 'trip-A', gmail_monitor: { error: 'reconnect', missing: [] },
      }))
      await getTrip()
    }
    expect(a.gmailExpiresAt()).toBe(0)
    expect(a.resumeBookings()).toBe(true)
    expect(a.resumeLegacyId()).toBe('legacy')
    expect(JSON.parse(sessionStorage.getItem(active)!).id).toBe('trip-A')
    expect(JSON.parse(localStorage.getItem(storage)!).user.id).toBe('A')
    network.mockResolvedValueOnce(json({})).mockResolvedValueOnce(json({}))
    await a.signOut()
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    expect(a.resumeBookings()).toBeFalsy()
    expect(a.resumeLegacyId()).toBeUndefined()
  })

  it.each(['trip', 'bookings'] as const)('같은 계정 재연결 후 %s 화면으로 돌아간다', async returnTo => {
    const { googleRedirect, completeGoogle, takeCallback, resumeBookings, gmailExpiresAt } = await import('./googleAuth')
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    sessionStorage.setItem(active, JSON.stringify({ owner: 'A', scenario: 'custom', id: 'trip-A' }))
    await googleRedirect(origin, true, returnTo)
    network.mockResolvedValueOnce(json(tokens('A'))).mockResolvedValueOnce(opened())
    await completeGoogle(takeCallback()!)
    expect(resumeBookings()).toBe(returnTo === 'bookings')
    expect(gmailExpiresAt()).toBeGreaterThan(Date.now())
    expect(JSON.parse(sessionStorage.getItem(active)!).id).toBe('trip-A')
    const { getTrip } = await import('./api')
    network.mockResolvedValueOnce(json({
      scenario_id: 'custom', instance_id: 'trip-A', gmail_monitor: { error: 'reconnect', missing: [] },
    }))
    expect(await getTrip()).toMatchObject({ instance_id: 'trip-A' })
    expect(gmailExpiresAt()).toBe(0)
    expect(resumeBookings()).toBe(returnTo === 'bookings')
    expect(JSON.parse(localStorage.getItem(storage)!).user.id).toBe('A')
  })

  it('로그인만 한 경우와 다른 계정으로 재연결한 경우 Gmail 토큰을 쓰지 않는다', async () => {
    const { googleRedirect, takeCallback, completeGoogle, gmailExpiresAt } = await import('./googleAuth')
    await googleRedirect(origin)
    network.mockResolvedValueOnce(json(tokens('A')))
    await completeGoogle(takeCallback()!)
    expect(gmailExpiresAt()).toBe(0)
    await googleRedirect(origin, true)
    network.mockResolvedValueOnce(json(tokens('B')))
    await expect(completeGoogle(takeCallback()!)).rejects.toThrow('현재 로그인한')
    expect(JSON.parse(localStorage.getItem(storage)!).user.id).toBe('A')
    expect(gmailExpiresAt()).toBe(0)
    expect(network.mock.calls.map(([url]) => url)).not.toContain(backend + '/gmail/session')
  })
})

describe('Google 로그인 필수', () => {
  it.each(['', '?demo', '?view=onboarding', '?view=routie'])('기존 익명 세션으로 %s을 열어도 로그인 전에는 여행을 읽거나 만들지 않는다', async path => {
    location.search = path
    localStorage.setItem('reroute.session.' + auth, JSON.stringify(tokens('old', true)))
    localStorage.setItem(storage, JSON.stringify(tokens('anon', true)))
    const { startAccount } = await import('../pages/AccountPage')
    expect(await startAccount()).toEqual({})
    await expect((await import('./api')).getTrip()).rejects.toThrow('Google')
    expect(network).not.toHaveBeenCalled()
  })

  it('Supabase 없는 로컬 재생만 허용하고 배포 설정이 없으면 중단한다', async () => {
    vi.stubEnv('VITE_SUPABASE_URL', '')
    vi.stubEnv('VITE_SUPABASE_PUBLISHABLE_KEY', '')
    location.search = ''
    const { startAccount } = await import('../pages/AccountPage')
    expect(await startAccount()).toBeNull()
    vi.stubGlobal('location', new URL('https://app.example/?demo'))
    expect(await startAccount()).toMatchObject({ retry: true })
    expect(network).not.toHaveBeenCalled()
  })

  it('다른 탭에서 종료된 세션으로 시연 화면도 열지 않는다', async () => {
    location.search = '?demo'
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    network.mockResolvedValueOnce(json({}, 401))
    const { startAccount } = await import('../pages/AccountPage')
    expect(await startAccount()).toMatchObject({ retry: true })
    expect(network.mock.calls.map(([url]) => url)).toEqual([auth + '/auth/v1/user'])
  })

  it('인증 잠금을 기다리다 다른 탭에서 로그아웃하면 게스트를 자동 생성하지 않는다', async () => {
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    vi.stubGlobal('navigator', { locks: { request: (_: string, run: () => Promise<unknown>) => {
      localStorage.removeItem(storage)
      return run()
    } } })
    const { session } = await import('./session')
    await expect(session()).rejects.toThrow('로그인')
    expect(network).not.toHaveBeenCalled()
  })

  it('여행 선택이 남아 있어도 만료된 Google 세션을 갱신하지 못하면 앱을 열지 않는다', async () => {
    location.search = ''
    localStorage.setItem(storage, JSON.stringify({ ...tokens('A'), expires_at: 1 }))
    sessionStorage.setItem(active, JSON.stringify({ owner: 'A', id: 'jeju', scenario: 'custom' }))
    network.mockResolvedValueOnce(json({}, 401))
    const { startAccount } = await import('../pages/AccountPage')
    expect(await startAccount()).toMatchObject({ retry: true })
    expect(network.mock.calls.map(([url]) => url)).toEqual([auth + '/auth/v1/token?grant_type=refresh_token'])
  })

  it('Google 로그인은 탭에 보관한 PKCE 검증값으로 한 번만 교환하고 Gmail 권한과 공급자 토큰을 쓰지 않는다', async () => {
    const { googleRedirect, takeCallback, completeGoogle } = await import('./googleAuth')
    const url = new URL(await googleRedirect(origin))
    expect(url.pathname).toBe('/auth/v1/authorize')
    expect(url.searchParams.get('provider')).toBe('google')
    expect(url.searchParams.get('redirect_to')).toBe(origin + '/')
    expect(url.searchParams.get('code_challenge_method')).toBe('s256')
    expect(url.searchParams.has('scopes')).toBe(false)
    const callback = takeCallback()!
    expect(history.replaceState).toHaveBeenCalledWith(null, '', '/')
    expect(takeCallback()?.pending).toBeNull()
    network.mockResolvedValueOnce(json(tokens('A')))
    await completeGoogle(callback)
    const [endpoint, req] = network.mock.calls[0]
    const body = JSON.parse(req.body)
    expect(endpoint).toBe(auth + '/auth/v1/token?grant_type=pkce')
    expect(body.auth_code).toBe('test-code')
    expect(url.href).not.toContain(body.code_verifier)
    const challenge = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(body.code_verifier))
    expect(Buffer.from(challenge).toString('base64url')).toBe(url.searchParams.get('code_challenge'))
    expect(localStorage.getItem(storage)).not.toContain('do-not-save')
    expect(network).toHaveBeenCalledTimes(1)
  })

  it.each(['익명', '다른 공급자', '취소', '만료', '다른 탭', '교환 실패'])('%s이면 세션을 덮어쓰지 않는다', async reason => {
    const a = await import('./googleAuth')
    await a.googleRedirect(origin)
    if (reason === '취소') location.search = '?error=access_denied'
    if (reason === '만료') vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 3600_000)
    if (reason === '다른 탭') localStorage.setItem(storage, JSON.stringify(tokens('C')))
    const prior = localStorage.getItem(storage)
    const next = tokens('B', reason === '익명')
    if (reason === '다른 공급자') next.user.app_metadata.provider = 'email'
    network.mockResolvedValueOnce(reason === '교환 실패' ? json({}, 400) : json(next))
    await expect(a.completeGoogle(a.takeCallback()!)).rejects.toThrow()
    expect(localStorage.getItem(storage)).toEqual(prior)
    if (['취소', '만료', '다른 탭'].includes(reason)) expect(network).not.toHaveBeenCalled()
    vi.restoreAllMocks()
  })

  it('새 브라우저는 최근 진행 중인 여행을 조회하고 새 예제를 만들지 않는다', async () => {
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    sessionStorage.setItem(active, JSON.stringify({ owner: 'B', id: 'old', scenario: 'custom' }))
    network.mockResolvedValueOnce(json([
      { id: 'done', finished_at: 'yesterday' }, { id: 'gone', needs_reselection: true },
      { id: 'mine', scenario_id: 'custom' }, { id: 'older', scenario_id: 'S1' },
    ])).mockResolvedValueOnce(json({ instance_id: 'mine', scenario_id: 'custom' }))
    const api = await import('./api')
    await api.resumeAccount()
    expect((await api.getTrip()).instance_id).toBe('mine')
    expect(network.mock.calls.map(([url]) => url)).toEqual([backend + '/trips', backend + '/trip'])
    expect(network.mock.calls[0][1].headers['X-Trip-Id']).toBeUndefined()
    expect(network.mock.calls[1][1].headers).toMatchObject({ Authorization: 'Bearer access-A', 'X-Trip-Id': 'mine' })
  })

  it('여행 목록 오류는 빈 여행으로 대체하지 않는다', async () => {
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    network.mockResolvedValueOnce(json({}, 503))
    await expect((await import('./api')).resumeAccount()).rejects.toThrow()
    expect(network).toHaveBeenCalledTimes(1)
    expect(sessionStorage.getItem(active)).toBeNull()
  })

  it('계정 전환 직전 요청의 늦은 응답을 화면에 반영하지 않는다', async () => {
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    network.mockImplementationOnce(async () => {
      localStorage.setItem(storage, JSON.stringify(tokens('B')))
      return json([{ id: 'old', scenario_id: 'custom' }])
    })
    await expect((await import('./api')).resumeAccount()).rejects.toMatchObject({ status: 412 })
    expect(sessionStorage.getItem(active)).toBeNull()
  })

  it('로그아웃하면 서버 Gmail 세션도 지우고 게스트로 전환하지 않는다', async () => {
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    network.mockResolvedValueOnce(json({ expires_at: 0 })).mockResolvedValueOnce(json({}))
    const a = await import('./googleAuth')
    expect(await a.signOut()).toBe(true)
    expect(network.mock.calls.map(([url, req]) => [url, req.method])).toEqual([
      [backend + '/gmail/session', 'DELETE'], [auth + '/auth/v1/logout?scope=local', 'POST'],
    ])
    location.search = ''
    expect(await (await import('../pages/AccountPage')).startAccount()).toEqual({})
    expect(network).toHaveBeenCalledTimes(2)
  })

  it('서버가 응답하지 않아도 이 기기의 Google 세션은 지운다', async () => {
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    network.mockRejectedValueOnce(new Error('offline'))
    expect(await (await import('./googleAuth')).signOut()).toBe(false)
    expect(localStorage.getItem(storage)).toBeNull()
  })

  it('이 탭에서 시작하지 않은 콜백은 주소에서 지우고 교환하지 않는다', async () => {
    const a = await import('./googleAuth')
    await expect(a.completeGoogle(a.takeCallback()!)).rejects.toThrow('만료')
    expect(history.replaceState).toHaveBeenCalledWith(null, '', '/')
    expect(network).not.toHaveBeenCalled()
  })

})

describe('여행별 Gmail 자동 감지', () => {
  it('별도 동의를 받은 여행에서만 오프라인 권한을 요청하고 Google 갱신 권한을 서버로 한 번 전달한다', async () => {
    const saved = { owner: 'A', scenario: 'custom', id: 'trip-A' }
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    sessionStorage.setItem(active, JSON.stringify(saved))
    const { googleRedirect } = await import('./googleAuth')
    const regular = new URL(await googleRedirect(origin, true, 'trip'))
    expect(regular.searchParams.has('access_type')).toBe(false)
    const url = new URL(await googleRedirect(origin, true, 'trip', undefined, 'trip-A'))
    expect(url.searchParams.get('access_type')).toBe('offline')
    expect(url.searchParams.get('prompt')).toContain('consent')
    const { startAccount } = await import('../pages/AccountPage')
    network.mockResolvedValueOnce(json({ ...tokens('A'), provider_refresh_token: 'test-watch-grant' }))
      .mockResolvedValueOnce(opened()).mockResolvedValueOnce(json({ status: 'active' }))
    expect(await startAccount()).toBeNull()
    // 일반 연결(55분 세션)에는 접근 토큰만, 갱신 권한은 감지 등록에만
    expect(network.mock.calls[1][0]).toBe(backend + '/gmail/session')
    expect(network.mock.calls[1][1].body).not.toContain('test-watch-grant')
    const [endpoint, req] = network.mock.calls[2]
    expect(endpoint).toBe(backend + '/gmail/watch')
    expect(req.headers).toMatchObject({ 'X-Gmail-Refresh': 'test-watch-grant', 'X-Gmail-Consent': 'flight-watch-v1',
      'X-Trip-Id': 'trip-A', Authorization: 'Bearer access-A' })
    expect(req.headers['X-Gmail-Access']).toBeUndefined()
    expect(localStorage.getItem(storage)).not.toContain('test-watch-grant')
    expect(sessionStorage.getItem(storage + '.google.flow')).toBeNull()
    const { gmailWatch } = await import('./api')
    network.mockResolvedValueOnce(json({ status: 'active' })).mockResolvedValueOnce(json({ status: 'off' }))
    await gmailWatch('trip-A')
    await gmailWatch('trip-A', true)
    expect(network.mock.calls[4][1].method).toBe('DELETE')
    expect(JSON.stringify(network.mock.calls.slice(3))).not.toContain('test-watch-grant')
  })

  it.each(['no-grant', 'other-trip', 'cancel'])('자동 감지 요청을 거절하고 로그인과 선택을 유지한다 (%s)', async cause => {
    localStorage.setItem(storage, JSON.stringify(tokens('A')))
    sessionStorage.setItem(active, JSON.stringify({ owner: 'A', scenario: 'custom', id: 'trip-A' }))
    const { googleRedirect } = await import('./googleAuth')
    await googleRedirect(origin, true, 'trip', undefined, cause === 'other-trip' ? 'trip-B' : 'trip-A')
    if (cause === 'cancel') location.search = '?error=access_denied'
    else network.mockResolvedValueOnce(json({ ...tokens('A'), provider_refresh_token: cause === 'no-grant' ? undefined : 'test-watch-grant' }))
    const { startAccount } = await import('../pages/AccountPage')
    expect((await startAccount())?.message).toBeTruthy()
    expect(network.mock.calls.some(([url]) => url.includes('/gmail/watch'))).toBe(false)
    expect(JSON.parse(localStorage.getItem(storage)!).user.id).toBe('A')
    expect(JSON.parse(sessionStorage.getItem(active)!).id).toBe('trip-A')
  })
})
