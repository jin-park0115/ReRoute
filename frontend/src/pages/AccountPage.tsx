import { CornerUpRight, MapPin, Plane, ShieldCheck } from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'
import { Routie, myRoutie } from '../components/chat/Routie'
import { Busy } from '../components/common/ui'
import { clearAccountTab, resumeAccount } from '../services/api'
import { accountEmail, completeGoogle, googleAvailable, googleRedirect, hasGuest, openGuest, signOut, takeCallback } from '../services/googleAuth'
import { personal, readSession, session, storage } from '../services/session'

interface Screen { message?: string; retry?: boolean }
const frame = 'mx-auto flex min-h-dvh max-w-[440px] flex-col bg-white px-6 min-[600px]:shadow-[0_0_55px_#173c431a]'

// React StrictMode가 다시 마운트해도 일회용 코드는 한 번만 교환한다.
export async function startAccount(): Promise<Screen | null> {
  const callback = takeCallback()
  if (!personal) return null
  const params = new URLSearchParams(location.search)
  if (callback) {
    try {
      await completeGoogle(callback)
    } catch (e) {
      return { message: e instanceof Error && /[가-힣]/.test(e.message) ? e.message : 'Google 로그인에 실패했어요. 다시 시도해 주세요.' }
    }
  }
  if (params.has('demo')) return null
  if (params.has('account')) return {}
  const current = readSession()
  if (!current) {
    // Google을 켜기 전에는 기존 게스트 온보딩을 유지한다.
    try {
      if (hasGuest() || await googleAvailable()) return {}
    } catch {
      return { message: '로그인 설정을 불러오지 못했어요. 다시 시도하거나 게스트로 시작할 수 있어요.', retry: true }
    }
  }
  try {
    // 이전 탭에서 여행을 골라 둔 경우에도 만료된 세션을 먼저 확인한다.
    if (current?.user.email && current.expires_at <= Date.now() / 1000 + 60) await session()
    await resumeAccount(params.has('resumeGuest'))
  } catch {
    return { message: '저장된 여행을 불러오지 못했어요. 연결을 확인하고 다시 시도해 주세요.', retry: true }
  }
  return null
}

export function AccountGate({ boot, children }: { boot: Promise<Screen | null>; children: ReactNode }) {
  const [page, setPage] = useState<Screen | null>()
  const [unavailable, setUnavailable] = useState(false)
  useEffect(() => {
    boot.then(setPage, () => setUnavailable(true))
    if (!personal) return
    function changed(e: StorageEvent) {
      if (e.key !== storage && e.key !== null) return
      const before = JSON.parse(e.oldValue ?? 'null')?.user
      const after = JSON.parse(e.newValue ?? 'null')?.user
      if (e.key && before?.id === after?.id && before?.email === after?.email) return
      clearAccountTab()
      location.replace('/')
    }
    function restored(e: PageTransitionEvent) {
      if (e.persisted) location.reload()
    }
    window.addEventListener('storage', changed)
    window.addEventListener('pageshow', restored)
    return () => {
      window.removeEventListener('storage', changed)
      window.removeEventListener('pageshow', restored)
    }
  }, [boot])
  if (unavailable) return <main className={frame + ' justify-center gap-4'}>
    <p role="alert">여행 계정을 확인하지 못했어요. 이 사이트의 브라우저 저장 공간을 확인해 주세요.</p>
    <button className="primary" onClick={() => location.reload()}>다시 시도</button>
  </main>
  if (page === null) return children
  if (!page) return <main className={frame}><Busy text="여행 계정을 확인하고 있어요" /></main>
  return <AccountPage {...page} />
}

function GoogleMark() {
  return <svg width="20" height="20" viewBox="0 0 48 48" aria-hidden="true">
    <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5Z" />
    <path fill="#4285F4" d="M46.98 24.55c0-1.57-.14-3.09-.38-4.55H24v9.02h12.94a11.07 11.07 0 0 1-4.79 7.27l7.73 6c4.51-4.18 7.1-10.36 7.1-17.74Z" />
    <path fill="#FBBC05" d="M10.54 28.59a14.54 14.54 0 0 1 0-9.18l-7.98-6.19A23.98 23.98 0 0 0 0 24c0 3.88.93 7.54 2.56 10.78Z" />
    <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.88-5.81l-7.73-6c-2.15 1.45-4.92 2.31-8.15 2.31-6.26 0-11.57-4.22-13.46-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48Z" />
  </svg>
}

function AccountPage({ message, retry }: Screen) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(message)
  const email = accountEmail()
  const guest = !email && !!readSession()
  const [existing, setExisting] = useState(false)
  const link = guest && !existing
  async function run(action: 'login' | 'link' | 'guest' | 'logout') {
    setBusy(true)
    setError('')
    try {
      if (action === 'logout') {
        clearAccountTab()
        if (await signOut()) location.replace('/?account')
        else setError('이 기기에서 로그아웃했어요. 서버의 세션 종료 여부는 확인하지 못했어요.')
      } else if (action === 'guest') {
        const returning = hasGuest()
        await openGuest()
        location.replace(returning ? '/?resumeGuest' : '/')
      } else {
        if (!await googleAvailable()) {
          setError('아직 Google 로그인이 설정되지 않았어요. 게스트로 이용할 수 있어요.')
          return
        }
        location.assign(await googleRedirect(action, location.origin))
      }
    } catch {
      setError(action === 'link' ? 'Google 연결을 시작하지 못했어요. 현재 여행은 그대로예요.' :
        '계정을 확인하지 못했어요. 연결 상태를 확인하고 다시 시도해 주세요.')
    } finally {
      setBusy(false)
    }
  }
  return (
    <main className={frame + ' fade-in pb-[calc(24px+env(safe-area-inset-bottom))]'}>
      <div className="flex h-17 items-center gap-1 text-[22px] font-bold tracking-[-1px] text-primary">
        <CornerUpRight size={22} strokeWidth={2.4} aria-hidden /> ReRoute
      </div>
      <div className="my-auto py-6 text-center">
        <div className="relative mx-auto mb-7 grid h-44 max-w-80 place-items-center" aria-hidden>
          <div className="absolute size-44 rounded-full bg-chosen-bg" />
          <svg className="absolute w-full" viewBox="0 0 320 140" fill="none" aria-hidden>
            <path d="M25 92C70 15 105 51 120 72S200 146 289 45" stroke="#73b7aa" strokeWidth="2" strokeDasharray="3 6" strokeLinecap="round" />
          </svg>
          <Plane className="absolute top-[60%] left-[3%] text-primary" size={26} />
          <MapPin className="absolute top-[13%] right-[5%] text-primary" size={28} />
          <div className="relative"><Routie sheet={myRoutie()} size={128} /></div>
        </div>
        <h1 className="text-[28px]">{email ? '내 여행 계정' : link ? '이 여행을 Google에 연결해요' :
          existing ? '기존 계정으로 로그인' : '어디서든 내 여행 이어보기'}</h1>
        <p className="mt-3 text-[16px] leading-6 text-sub">{email ? <span className="break-all">{email}</span>
          : link ? '지금까지 만든 여행과 취향을 다른 기기에서도 그대로 볼 수 있어요.'
          : existing ? '이 기기의 게스트 여행은 따로 보관해요. 계정의 여행과 합쳐지지 않아요.'
          : <>바뀐 일정부터 루티와 나눈 대화까지<br />Google 계정으로 다시 불러올 수 있어요.</>}</p>
      </div>
      <div className="flex flex-col gap-2">
        {error && <p role="alert" className="mb-2 rounded-2xl bg-warn-bg p-4 text-sm text-warn">{error}</p>}
        {retry && <button className="primary" onClick={() => location.replace('/')}>다시 시도</button>}
        {email ? <>
          {!retry && <button className="primary" onClick={() => location.replace('/')}>내 여행으로 돌아가기</button>}
          <button className="min-h-12 text-primary" disabled={busy} onClick={() => run('logout')}>이 기기에서 로그아웃</button>
        </> : <>
          <button className="flex min-h-13 items-center justify-center gap-3 rounded-full border border-[#747775] bg-white font-medium text-[#1f1f1f] disabled:opacity-50"
            disabled={busy} onClick={() => run(link ? 'link' : 'login')}>
            <GoogleMark />{link ? 'Google 계정 연결' : 'Google로 로그인'}
          </button>
          {guest && <button disabled={busy} className="min-h-11 text-primary" onClick={() => setExisting(!existing)}>
            {existing ? '현재 여행을 Google에 연결하기' : '이미 쓰고 있는 계정으로 로그인'}
          </button>}
          <button className="min-h-12 text-sub" disabled={busy} onClick={() => guest ? location.replace('/') : run('guest')}>
            {guest ? '현재 여행으로 돌아가기' : hasGuest() ? '이 기기의 게스트 여행 열기' : '게스트로 시작하기'}
          </button>
          <p className="mt-2 flex items-center justify-center gap-1.5 text-[13px] text-sub">
            <ShieldCheck size={16} aria-hidden />로그인만으로 Gmail을 읽지 않아요.
          </p>
        </>}
      </div>
    </main>
  )
}
