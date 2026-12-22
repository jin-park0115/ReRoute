import { authRequest, authUrl, locked, parseSession, readSession, session, storage } from './session'

const pendingKey = storage + '.google.flow'
interface Flow { verifier: string; started: number; gmail: boolean; owner?: string; returnTo?: 'bookings' | 'trip'; legacyId?: string; watchTrip?: string }

// Gmail 토큰은 동의 직후 서버에 한 번 넘기고 잊는다. 서버는 HttpOnly 쿠키로 세션을 묶고(처음부터 55분),
// 이 탭은 주인과 끝나는 시각만 안다. Supabase 갱신 토큰과 섞지 않는다.
const API = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')
let mailbox: { owner: string; until: number } | undefined

async function gmailSession(method: 'GET' | 'POST' | 'DELETE', access: string, body?: object): Promise<number> {
  const res = await fetch(API + '/gmail/session', {
    method, cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(15000),
    headers: { Authorization: 'Bearer ' + access, 'Content-Type': 'application/json' },
    ...(body ? { body: JSON.stringify(body) } : {}),
  })
  if (!res.ok) throw new Error('Gmail을 연결하지 못했어요. 메일 연결 없이도 여행을 계속할 수 있어요.')
  const until = (await res.json()).expires_at
  return typeof until === 'number' ? until : 0
}

/** 새로고침 뒤 서버에 남은 Gmail 세션(같은 계정, 처음 연결부터 55분)을 이어 받는다 */
export async function loadGmail() {
  if (!API || !readSession()?.user.email) return
  const current = await session()
  const until = await gmailSession('GET', current.access_token).catch(() => 0)
  if (readSession()?.user.id !== current.user.id) return
  mailbox = until > Date.now() ? { owner: current.user.id, until } : undefined
}
// 첫 여행 조회에서 Gmail 권한이 거부돼도 예약 선택 화면으로 돌아가야 한다.
let bookingReturn: { owner: string; legacyId?: string } | undefined

export function resumeBookings() {
  return !!bookingReturn && bookingReturn.owner === readSession()?.user.id
}

export function resumeLegacyId() {
  return resumeBookings() ? bookingReturn?.legacyId : undefined
}

export function forgetGmail() { mailbox = undefined }

export function clearGmail() {
  forgetGmail()
  bookingReturn = undefined
}

export function gmailExpiresAt() {
  return mailbox && mailbox.owner === readSession()?.user.id ? mailbox.until : 0
}

export const accountEmail = () => readSession()?.user.email || ''

function base64url(bytes: Uint8Array) {
  return btoa(String.fromCharCode(...bytes)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '')
}

export async function googleRedirect(origin: string, gmail = false, returnTo: 'trip' | 'bookings' = 'bookings', legacyId?: string, watchTrip?: string) {
  const current = readSession()
  if (gmail && !current) throw new Error('Gmail을 연결하려면 먼저 Google로 로그인해 주세요.')
  if (current && !gmail) throw new Error('먼저 로그아웃해 주세요.')
  const verifier = base64url(crypto.getRandomValues(new Uint8Array(32)))
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))
  const params = new URLSearchParams({
    provider: 'google', redirect_to: origin + '/', prompt: gmail ? 'select_account consent' : 'select_account',
    code_challenge: base64url(new Uint8Array(digest)), code_challenge_method: 's256',
  })
  if (gmail) {
    if (watchTrip) params.set('access_type', 'offline')
    params.set('scopes', 'openid email profile https://www.googleapis.com/auth/gmail.readonly')
    if (current) params.set('login_hint', current.user.email)
  }
  const target = authUrl('/authorize?' + params)
  const flow: Flow = { verifier, started: Date.now(), gmail, owner: current?.user.id, returnTo, legacyId, watchTrip }
  sessionStorage.setItem(pendingKey, JSON.stringify(flow))
  return target
}

// URL에서 먼저 제거한다. 탭별 일회용 PKCE 검증값이 없는 응답은 사용하지 않는다.
export function takeCallback() {
  const params = new URLSearchParams(location.search)
  const hash = new URLSearchParams(location.hash.slice(1))
  if (!['code', 'error', 'error_code', 'access_token', 'refresh_token'].some(k => params.has(k) || hash.has(k))) return null
  history.replaceState(null, '', '/')
  const pending = sessionStorage.getItem(pendingKey)
  sessionStorage.removeItem(pendingKey)
  return { pending, code: params.get('code'), error: params.get('error_code') || hash.get('error_code')
    || params.get('error') || hash.get('error') }
}

export async function completeGoogle(callback: NonNullable<ReturnType<typeof takeCallback>>,
  enroll?: (owner: string, trip: string, refresh: string) => Promise<void>) {
  const flow: Flow | null = JSON.parse(callback.pending ?? 'null')
  if (!flow || !flow.verifier || Date.now() - flow.started > 15 * 60_000) {
    throw new Error('로그인 요청이 만료됐어요. 이 탭에서 다시 시작해 주세요.')
  }
  if (flow.gmail && !flow.owner) throw new Error('먼저 Google로 로그인한 뒤 Gmail을 연결해 주세요.')
  if (callback.error || !callback.code) {
    if (flow.gmail && readSession()?.user.id === flow.owner) {
      throw new Error('Gmail을 연결하지 않았어요. 메일 연결 없이도 여행을 계속할 수 있어요.')
    }
    throw new Error('Google 로그인을 완료하지 못했어요. 다시 시도해 주세요.')
  }
  const { id, grant } = await locked(async () => {
    if (readSession()?.user.id !== flow.owner) throw new Error('다른 탭에서 계정이 바뀌었어요.')
    const response = await authRequest('/token?grant_type=pkce', {
      auth_code: callback.code, code_verifier: flow.verifier,
    })
    const result = await parseSession(response.clone())
    const provider = flow.gmail ? await response.json() : null
    const token = provider?.provider_token
    if (readSession()?.user.id !== flow.owner) throw new Error('다른 탭에서 계정이 바뀌었어요.')
    if (flow.owner && result.user.id !== flow.owner) throw new Error('현재 로그인한 Google 계정으로 연결해 주세요.')
    if (flow.gmail && (typeof token !== 'string' || !token)) throw new Error('Gmail 권한을 받지 못했어요. 메일 연결 없이도 여행을 계속할 수 있어요.')
    localStorage.setItem(storage, JSON.stringify(result))
    clearGmail()
    if (typeof token === 'string' && token) {
      mailbox = { owner: result.user.id, until: await gmailSession('POST', result.access_token, { token }) }
      if (flow.returnTo !== 'trip') bookingReturn = { owner: result.user.id, legacyId: flow.legacyId }
    }
    return { id: result.user.id, grant: flow.watchTrip && provider?.provider_refresh_token }
  })
  if (flow.gmail && flow.watchTrip) {
    if (!enroll || !grant || typeof grant !== 'string') throw new Error('자동 감지 권한을 받지 못했어요. 여행에서 다시 연결해 주세요.')
    await enroll(id, flow.watchTrip, grant)
  }
  return id
}

export async function signOut() {
  const owner = readSession()?.user.id
  return locked(async () => {
    const current = readSession()
    if (!current?.user.email || current.user.id !== owner) return false
    sessionStorage.removeItem(pendingKey)
    clearGmail()
    await gmailSession('DELETE', current.access_token).catch(() => 0) // 서버의 Gmail 세션도 지운다
    localStorage.removeItem(storage)
    // 네트워크가 끊겨도 이 브라우저에서는 즉시 세션을 버린다.
    try {
      return (await authRequest('/logout?scope=local', {}, current.access_token, 5000)).ok
    } catch {
      return false
    }
  })
}
