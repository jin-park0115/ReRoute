// 시연 모드(?demo)에서만: 기록 재생 표시, 시나리오 전환, 외부 이벤트(업체 회신·정정 메일 등) 받기, 처음부터
import { RotateCcw, Server, SkipForward, X } from 'lucide-react'
import { useState } from 'react'
import type { Replay } from '../../hooks/useReplay'
import { API_URL, ping } from '../../services/api'
import { personal } from '../../services/session'
import { won } from '../../services/tripView'

const USER_EVENT: Record<string, string> = {
  user_approved: '승인', user_rejected: '거절·다른 방법 선택', user_answer: '질문에 답하기',
}

type ServerState = 'unknown' | 'checking' | 'up' | 'down'
const SERVER_TEXT: Record<ServerState, string> = {
  unknown: '확인 전', checking: '확인 중… (잠들어 있으면 1분쯤 걸려요)', up: '깨어 있음', down: personal ? '응답 없음 · 변경을 저장할 수 없어요' : '응답 없음 · 기록으로 재생해요',
}

/** 서버(#125) 상태와 깨우기. 무료 요금제는 15분 쉬면 잠들어서 촬영 전에 한 번 깨운다 */
function ServerBox({ by }: { by?: 'server' | 'record' }) {
  const [state, setState] = useState<ServerState>('unknown')
  const wake = () => {
    setState('checking')
    ping(60000).then((ok) => setState(ok ? 'up' : 'down'))
  }
  if (!API_URL) return <p className="sub">서버 주소가 없어 기록 재생만 해요.</p>
  return (
    <div className="box">
      <div className="flex items-center justify-between gap-2">
        <b className="flex items-center gap-1.5 text-sm"><Server size={15} aria-hidden /> 서버 · {SERVER_TEXT[state]}</b>
        <button type="button" className="link" disabled={state === 'checking'} onClick={wake}>깨우기</button>
      </div>
      <p className="sub">{personal ? '승인·거절은 연결된 여행에서만 처리해요. 처음부터 다시 시작해도 설정과 선호를 유지해요.' : '승인·거절은 서버가 처리하고, 안 되면 기록으로 이어 가요. 서버도 녹화 재생이라 AI 비용이 없어요.'}</p>
      {by && <p className="sub">마지막 승인·거절: {by === 'server' ? '서버가 처리' : '기록 재생'}</p>}
    </div>
  )
}

export function DemoPanel({ r }: { r: Replay }) {
  const [open, setOpen] = useState(false)
  if (r.load.status !== 'ready' || !r.run) return null
  const { index } = r.load
  const steps = r.run.record.steps
  const next = r.next
  const log = r.run.log.slice(0, r.pos)
  const ai = log.reduce((n, l) => n + l.llm_calls, 0)
  const runTs = r.run.log[0]?.ts.slice(0, 19).replace('T', ' ')

  return (
    <>
      <div className="-mx-[21px] flex items-center justify-between gap-2 bg-icon-bg px-[21px] py-1.5 text-xs text-icon max-[370px]:-mx-3.5 max-[370px]:px-3.5">
        <span>기록 재생 중 · 실제 발송·예약 변경 없음</span>
        <button type="button" className="min-h-8 rounded-lg bg-white px-2.5" onClick={() => setOpen(true)}>시연 패널</button>
      </div>
      {open && (
        <div className="fixed inset-0 z-40 flex items-end justify-center bg-ink/30" onClick={() => setOpen(false)}>
          <div role="dialog" aria-label="시연 패널" onClick={(e) => e.stopPropagation()}
            className="fade-in max-h-[85dvh] w-[min(440px,100%)] overflow-y-auto rounded-t-3xl bg-white p-5 pb-[max(20px,env(safe-area-inset-bottom))]">
            <div className="flex items-center justify-between">
              <b>시연 패널</b>
              <button type="button" aria-label="닫기" className="grid size-11 place-items-center" onClick={() => setOpen(false)}><X size={20} /></button>
            </div>

            <p className="sub">시나리오</p>
            <div className="mt-1 grid gap-1.5">
              {index.scenarios.map((s) => r.load.status === 'ready' && r.load.failed[s.id] ? (
                // 못 읽은 장면만 사유와 다시 시도(#271). 다른 장면은 그대로 연다
                <div key={s.id} className="flex min-h-11 items-center justify-between gap-2 rounded-xl border-2 border-dashed border-choice px-3 py-2 text-sm">
                  <span><b>{s.id}</b> {s.title} <span className="sub">· 불러오지 못했어요 ({r.load.failed[s.id]})</span></span>
                  <button type="button" className="link flex shrink-0 items-center gap-1" onClick={() => r.retryRun(s.id)}>
                    <RotateCcw size={15} /> 다시 시도
                  </button>
                </div>
              ) : (
                <button key={s.id} type="button" onClick={() => r.select(s.id)}
                  className={`min-h-11 rounded-xl border-2 px-3 py-2 text-left text-sm font-normal ${s.id === r.runId ? 'border-chosen bg-chosen-bg' : 'border-choice'}`}>
                  <b>{s.id}</b> {s.title}{s.budget != null && ` (예산 ${won(s.budget)})`}
                </button>
              ))}
            </div>

            <div className="box">
              <div className="flex items-center justify-between">
                <b className="text-sm">이벤트 {r.pos} / {steps.length}</b>
                <button type="button" className="link flex items-center gap-1" onClick={r.reset}><RotateCcw size={15} /> 처음부터</button>
              </div>
              {!next && <p className="sub">기록의 마지막 이벤트까지 재생했어요.</p>}
              {next && next.source === 'user' && (
                <p className="sub">다음은 사용자 행동({USER_EVENT[next.type] ?? next.type})이에요. 화면의 버튼으로 진행해 주세요.</p>
              )}
              {next && next.source !== 'user' && (
                <>
                  <p className="sub">다음 소식: {next.body ?? next.type}</p>
                  <button type="button" className="primary mt-3 flex items-center justify-center gap-1.5" disabled={!!r.busy}
                    onClick={() => { r.advance(); setOpen(false) }}>
                    <SkipForward size={18} /> 다음 소식 받기
                  </button>
                </>
              )}
            </div>

            <ServerBox by={r.arrival && /^user_(approved|rejected)$/.test(r.arrival.event.type) ? r.arrival.by : undefined} />

            <details className="box">
              <summary>실행 기록 정보</summary>
              <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[13px]">
                <dt className="text-sub">기록</dt><dd>{r.run.entry.log}</dd>
                <dt className="text-sub">실행 시각</dt><dd>{runTs} (UTC)</dd>
                <dt className="text-sub">모드</dt><dd>{r.run.log[0]?.mode}</dd>
                <dt className="text-sub">AI 호출</dt><dd>{ai}회 (지금까지)</dd>
              </dl>
              {log.map((l) => (
                <p key={l.event_id} className="mt-2 text-[13px]"><b>{l.event_id} · {l.decision}</b><br /><span className="text-sub">{l.reason}</span></p>
              ))}
            </details>
          </div>
        </div>
      )}
    </>
  )
}
