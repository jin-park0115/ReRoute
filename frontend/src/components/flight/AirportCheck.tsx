import { hhmm } from '../../services/tripView'

export type AirportResult = {
  state: 'pending' | 'checking' | 'verified' | 'conflict' | 'unconfirmed' | 'api_only' | 'unavailable' | 'stale'
  status: 'scheduled' | 'delayed' | 'departed' | 'arrived' | 'cancelled' | null
  checked: string | null
  arrival: string | null
  mail_cancelled: boolean
}

export function AirportCheck({ result }: { result?: AirportResult }) {
  if (!result) return null
  const { state, status, checked, arrival, mail_cancelled } = result
  const label = {
    checking: '공항 운항정보 확인 대기 중이에요',
    pending: '운항 당일에 공항 정보를 확인해요',
    verified: '항공사 메일과 공항 정보가 일치해요',
    conflict: '메일과 공항 정보가 달라요. 항공사에 확인해 주세요.',
    unconfirmed: '공항에서 변경 내용을 아직 확인할 수 없어요',
    api_only: '한국공항공사 운항정보',
    unavailable: '공항 정보를 조회하지 못했어요',
    stale: '마지막 조회 기록이에요. 최신 정보는 확인이 필요해요.',
  }[state]
  const operation = status && {
    scheduled: arrival ? '도착 정보' : '예정 시각만 제공', delayed: '지연', departed: '출발', arrived: '도착', cancelled: '결항',
  }[status]
  const warn = mail_cancelled || status === 'cancelled' || status === 'delayed'
    || ['conflict', 'unavailable', 'unconfirmed'].includes(state)
  const tone = warn ? 'bg-warn-bg text-warn' : state === 'verified' ? 'bg-ok-bg' : 'bg-field text-sub'
  return <aside aria-live="polite" className={`mt-3 rounded-2xl p-4 text-sm ${tone}`}>
    {mail_cancelled && <p className="mb-1 font-bold">항공사에서 결항을 안내했어요.</p>}
    <strong>{label}</strong>
    {checked && <p className="mt-1 tabular-nums">
      {state !== 'api_only' && '한국공항공사 · '}{operation}
      {arrival && ` · 도착 ${hhmm(arrival, 'Asia/Seoul')}`}
      {' · '}{hhmm(checked, 'Asia/Seoul')} 조회
    </p>}
  </aside>
}
