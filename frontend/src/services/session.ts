// 공개 키만 사용한다. 브라우저가 전달한 사용자 ID는 서버의 인증 근거가 아니다.
const url = (import.meta.env.VITE_SUPABASE_URL ?? '').replace(/\/+$/, '')
const key = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY ?? ''
export const personal = !!(url || key)
export const storage = 'reroute.session.' + url
export interface Session {
  access_token: string; refresh_token: string; expires_at: number
  user: { id: string; email?: string; is_anonymous?: boolean }
}
export interface Scope { owner: string; id?: string; scenario: string }

export function readSession(): Session | null {
  return JSON.parse(localStorage.getItem(storage) ?? 'null')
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
  if (!result.access_token || !result.refresh_token || !result.user?.id || !Number.isFinite(expires)) {
    throw new Error('여행 계정 확인 실패')
  }
  const { id, email, is_anonymous } = result.user
  return { access_token: result.access_token, refresh_token: result.refresh_token, expires_at: expires,
    user: { id, email, is_anonymous } }
}

async function authenticate(): Promise<Session> {
  const previous = readSession()
  const now = Math.floor(Date.now() / 1000)
  if (previous && previous.expires_at > now + 60) return previous

  // 갱신 실패 때 새 익명 계정을 자동 생성하면 전에 저장한 여행을 잃어버린 것처럼 보인다.
  const path = previous ? '/token?grant_type=refresh_token' : '/signup'
  const response = await authRequest(path, previous ? { refresh_token: previous.refresh_token } : { data: {} })
  const session = await parseSession(response)
  if ((previous && previous.user.id !== session.user.id) || previous?.refresh_token !== readSession()?.refresh_token) {
    throw new Error('여행 계정이 변경됐어요.')
  }
  localStorage.setItem(storage, JSON.stringify(session))
  return session
}

// 같은 브라우저에서 동시에 열린 탭끼리 익명 로그인과 갱신을 직렬화한다.
let pending: Promise<Session> | undefined
export function locked<T>(action: () => Promise<T>): Promise<T> {
  return navigator.locks ? navigator.locks.request(storage, action) : action()
}

export function session() {
  if (!pending) {
    const owner = readSession()?.user.id
    pending = locked(async () => {
      // 갱신 대기 중 다른 탭에서 로그아웃하면 이전 화면이 새 게스트를 만들지 않는다.
      const current = readSession()
      if (owner !== current?.user.id && (owner || current?.user.email)) {
        throw new Error('여행 계정이 변경됐어요.')
      }
      return authenticate()
    }).finally(() => { pending = undefined })
  }
  return pending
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
