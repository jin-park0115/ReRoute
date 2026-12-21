import { authRequest, authUrl, locked, parseSession, readSession, session, storage, type Session } from './session'

const pendingKey = storage + '.google.flow'
const guestKey = storage + '.guest'
type Action = 'login' | 'link'
interface Flow { owner: string | null; action: Action; verifier: string; started: number }

export const accountEmail = () => readSession()?.user.email || ''
export const hasGuest = () => !!localStorage.getItem(guestKey)

export async function googleAvailable() {
  const response = await authRequest('/settings', undefined, undefined, 4000)
  if (!response.ok) throw new Error('인증 설정을 확인하지 못했어요.')
  return (await response.json()).external?.google === true
}

function base64url(bytes: Uint8Array) {
  return btoa(String.fromCharCode(...bytes)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '')
}

/** 로그인은 독립 계정을 연다. 연결은 익명 계정의 소유자 ID를 유지해야 한다. */
export async function googleRedirect(action: Action, origin: string) {
  const previous = readSession()
  if (action === 'link' && (!previous || previous.user.email)) throw new Error('게스트 여행을 먼저 열어 주세요.')
  const verifier = base64url(crypto.getRandomValues(new Uint8Array(32)))
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))
  const params = new URLSearchParams({
    provider: 'google', redirect_to: origin + '/', prompt: 'select_account',
    code_challenge: base64url(new Uint8Array(digest)), code_challenge_method: 's256',
  })
  let target = authUrl('/authorize?' + params)
  if (action === 'link') {
    const current = await session()
    if (current.user.id !== previous?.user.id || current.user.email) throw new Error('계정이 바뀌었어요.')
    params.set('skip_http_redirect', 'true')
    const response = await authRequest('/user/identities/authorize?' + params, undefined, current.access_token)
    if (!response.ok) throw new Error('Google 계정 연결 설정을 확인해 주세요.')
    const next = new URL((await response.json()).url)
    if (next.origin !== 'https://accounts.google.com' && next.origin !== new URL(target).origin) {
      throw new Error('인증 주소를 확인할 수 없어요.')
    }
    target = next.href
  }
  const flow: Flow = { action, verifier, owner: previous?.user.id ?? null, started: Date.now() }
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

export async function completeGoogle(callback: NonNullable<ReturnType<typeof takeCallback>>) {
  const flow: Flow | null = JSON.parse(callback.pending ?? 'null')
  if (!flow || !flow.verifier || Date.now() - flow.started > 15 * 60_000) {
    throw new Error('로그인 요청이 만료됐어요. 이 탭에서 다시 시작해 주세요.')
  }
  if (callback.error === 'identity_already_exists' || callback.error === 'email_exists') {
    throw new Error('이미 연결된 Google 계정이에요. 기존 여행을 보려면 Google로 로그인해 주세요.')
  }
  if (callback.error || !callback.code) throw new Error('Google 로그인을 완료하지 못했어요. 다시 시도해 주세요.')
  return locked(async () => {
    const prior = readSession()
    if ((prior?.user.id ?? null) !== flow.owner) throw new Error('다른 탭에서 계정이 바뀌었어요.')
    const result = await parseSession(await authRequest('/token?grant_type=pkce', {
      auth_code: callback.code, code_verifier: flow.verifier,
    }))
    if (!result.user.email || result.user.is_anonymous || (flow.action === 'link' && result.user.id !== flow.owner)
        || prior?.refresh_token !== readSession()?.refresh_token) {
      throw new Error('연결된 여행 계정을 확인하지 못했어요.')
    }
    // 별도 로그인으로 전환할 때만 이 기기의 게스트 여행을 따로 보존한다.
    if (prior && !prior.user.email && prior.user.id !== result.user.id) {
      localStorage.setItem(guestKey, JSON.stringify(prior))
    }
    localStorage.setItem(storage, JSON.stringify(result))
    return result.user.id
  })
}

export async function openGuest() {
  if (!hasGuest()) return session()
  return locked(async () => {
    let guest: Session = JSON.parse(localStorage.getItem(guestKey)!)
    if (readSession()) throw new Error('사용 중인 계정이 있어요.')
    const owner = guest.user.id
    if (guest.expires_at <= Date.now() / 1000 + 60) {
      guest = await parseSession(await authRequest('/token?grant_type=refresh_token', { refresh_token: guest.refresh_token }))
      if (guest.user.id !== owner || !guest.user.is_anonymous) throw new Error('기존 게스트 여행을 확인할 수 없어요.')
      localStorage.setItem(guestKey, JSON.stringify(guest))
    }
    const response = await authRequest('/user', undefined, guest.access_token)
    const user = response.ok && await response.json()
    if (!user.is_anonymous || user.id !== owner || guest.user.id !== owner || readSession()) {
      throw new Error('기존 게스트 여행을 확인할 수 없어요.')
    }
    localStorage.setItem(storage, JSON.stringify(guest))
    localStorage.removeItem(guestKey)
    return guest
  })
}

export async function signOut() {
  const owner = readSession()?.user.id
  return locked(async () => {
    const current = readSession()
    if (!current?.user.email || current.user.id !== owner) return false
    sessionStorage.removeItem(pendingKey)
    localStorage.removeItem(storage)
    // 네트워크가 끊겨도 이 브라우저에서는 즉시 세션을 버린다.
    try {
      return (await authRequest('/logout?scope=local', {}, current.access_token, 5000)).ok
    } catch {
      return false
    }
  })
}
