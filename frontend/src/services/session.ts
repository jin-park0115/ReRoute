// 공개 키만 사용한다. 브라우저가 전달한 사용자 ID는 서버의 인증 근거가 아니다.
const url = (import.meta.env.VITE_SUPABASE_URL ?? '').replace(/\/+$/, '')
const key = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY ?? ''
export const personal = !!(url || key)
// 기존 익명 세션을 재사용하거나 삭제하지 않는다.
export const storage = 'reroute.google.' + url
export interface Session {
  access_token: string; refresh_token: string; expires_at: number
  user: { id: string; email: string; is_anonymous: false; app_metadata: { provider: 'google' } }
}
export interface Scope { owner: string; id?: string; scenario: string }

export function readSession(): Session | null {
  try {
    const saved = JSON.parse(localStorage.getItem(storage) ?? 'null')
    return isGoogle(saved?.user) && saved.access_token && saved.refresh_token && Number.isFinite(saved.expires_at)
      ? saved : null
  } catch (e) {
    if (e instanceof SyntaxError) return null
    throw e
  }
}

function isGoogle(user?: Session['user']) {
  return user?.id && user.email && user.is_anonymous === false && user.app_metadata?.provider === 'google'
}

export function authUrl(path: string) {
  if (!url.startsWith('https://') || !key.startsWith('sb_publishable_')) throw new Error('개인화 연결 설정 오류')
  return url + '/auth/v1' + path
}

export function authRequest(path: string, body?: object, token?: string, timeout = 12000) {
  return fetch(authUrl(path), {
    method: body ? 'POST' : 'GET',
    headers: { apikey: key, 'Content-Type': 'application/json', ...(token ? { Authorization: 'Bearer ' + token } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(timeout), redirect: 'error', cache: 'no-store', referrerPolicy: 'no-referrer',
  })
}

// Google의 provider_token과 프로필 전체는 저장하지 않는다.
export async function parseSession(response: Response): Promise<Session> {
  if (!response.ok) throw new Error('여행 계정 연결 실패')
  const result = await response.json()
  const expires = result.expires_at ?? Math.floor(Date.now() / 1000) + result.expires_in
  if (!result.access_token || !result.refresh_token || !isGoogle(result.user) || !Number.isFinite(expires)) {
    throw new Error('여행 계정 확인 실패')
  }
  const { id, email } = result.user
  return { access_token: result.access_token, refresh_token: result.refresh_token, expires_at: expires,
    user: { id, email, is_anonymous: false, app_metadata: { provider: 'google' } } }
}

async function authenticate(owner: string): Promise<Session> {
  const previous = readSession()
  if (!previous || previous.user.id !== owner) throw new Error('Google 로그인이 필요해요.')
  if (previous.expires_at > Date.now() / 1000 + 60) return previous
  const response = await authRequest('/token?grant_type=refresh_token', { refresh_token: previous.refresh_token })
  const current = await parseSession(response)
  if (owner !== current.user.id || previous.refresh_token !== readSession()?.refresh_token) {
    throw new Error('여행 계정이 변경됐어요.')
  }
  localStorage.setItem(storage, JSON.stringify(current))
  return current
}

// 같은 브라우저에서 동시에 열린 탭끼리 로그인과 갱신을 직렬화한다.
let pending: Promise<Session> | undefined
export function locked<T>(action: () => Promise<T>): Promise<T> {
  return navigator.locks ? navigator.locks.request(storage, action) : action()
}

export async function session() {
  const owner = readSession()?.user.id
  if (!owner) throw new Error('Google 로그인이 필요해요.')
  pending ??= locked(() => authenticate(owner)).finally(() => { pending = undefined })
  const current = await pending
  if (current.user.id !== owner || readSession()?.user.id !== owner) throw new Error('여행 계정이 변경됐어요.')
  return current
}

/** 이미 선택한 여행이나 시연 화면을 열 때도 서버에서 계정 상태를 확인한다. */
export async function verifyAccount() {
  const current = await session()
  const response = await authRequest('/user', undefined, current.access_token)
  const user = response.ok && await response.json()
  if (!isGoogle(user) || user.id !== current.user.id || readSession()?.user.id !== user.id) {
    throw new Error('Google 계정을 다시 확인해 주세요.')
  }
}

const tripKey = (scope: Scope) => [storage, scope.owner, scope.scenario].join('.')

/** 로그인 잠금과 분리한다. 뒤 탭은 앞 탭의 생성·저장이 끝난 뒤 여행 ID를 읽는다. */
export async function withTripScope<T>(scenario: string, open: (scope: Scope) => Promise<T>): Promise<T> {
  const scope = { owner: (await session()).user.id, scenario }
  const name = tripKey(scope)
  const run = () => open({ ...scope, id: localStorage.getItem(name) ?? undefined })
  return navigator.locks ? navigator.locks.request(name, run) : run()
}

export function remember(scope: Scope, id: string) {
  localStorage.setItem(tripKey(scope), id)
}

export function forget(scope: Scope) {
  if (localStorage.getItem(tripKey(scope)) === scope.id) localStorage.removeItem(tripKey(scope))
}

export async function authHeaders(scope: Scope) {
  if (readSession()?.user.id !== scope.owner) throw new Error('여행 계정이 변경됐어요.')
  const current = await session()
  if (current.user.id !== scope.owner) throw new Error('여행 계정이 변경됐어요.')
  return {
    Authorization: 'Bearer ' + current.access_token,
    ...(scope.id ? { 'X-Trip-Id': scope.id } : {}),
  }
}
