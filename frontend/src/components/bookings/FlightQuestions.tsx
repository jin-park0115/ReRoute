import { useState } from 'react'
import type { FlightQuestion } from '../../types/records'
import { WaitButton } from '../common/ui'

export type AnswerFlight = (id: string, answer: 'yes' | 'no', after?: string) => Promise<unknown>

const clock = (iso: string, from?: string) =>
  (from && from.slice(0, 10) !== iso.slice(0, 10) ? `${+iso.slice(5, 7)}월 ${+iso.slice(8, 10)}일 ` : '') + iso.slice(11, 16)

function gap(from: string, to: string) {
  const m = Math.round((Date.parse(to) - Date.parse(from)) / 60000)
  const size = [Math.floor(Math.abs(m) / 60) && `${Math.floor(Math.abs(m) / 60)}시간`, Math.abs(m) % 60 && `${Math.abs(m) % 60}분`].filter(Boolean).join(' ')
  return `${size} ${m > 0 ? '늦어짐' : '빨라짐'}`
}

export function questionTitle(q: FlightQuestion) {
  if (q.kind === 'cancelled') return `${q.flight}편이 결항됐다는 메일이 왔어요`
  if (q.kind === 'unclear' || !q.after) return `${q.flight}편이 바뀌었다는 메일이 왔어요`
  return `${q.flight}편이 ${Date.parse(q.after) > Date.parse(q.arrive) ? '지연됐다는' : '빨라졌다는'} 메일이 왔어요`
}

/** 등록 안 된 발신자의 변경 메일을 묻는다. 사칭일 수 있어 메일 문장은 옮기지 않고 편명과 시각만 보여 준다 */
function Question({ q, busy, onAnswer }: { q: FlightQuestion; busy: boolean; onAnswer: AnswerFlight }) {
  const [step, setStep] = useState<'ask' | 'time' | 'cancel'>('ask')
  const [time, setTime] = useState((q.after ?? q.arrive).slice(0, 16))
  const [sending, setSending] = useState(false)
  const off = busy || sending
  async function answer(value: 'yes' | 'no', after?: string) {
    setSending(true)
    try { await onAnswer(q.id, value, after) } finally { setSending(false) }
  }
  return <section aria-label={questionTitle(q)} className="box text-sm">
    <b className="mb-1 block text-base">{questionTitle(q)}</b>
    {q.kind === 'delay' && q.after && <p className="tabular-nums">도착 {clock(q.arrive)} → {clock(q.after, q.arrive)} ({gap(q.arrive, q.after)})</p>}
    <p className="mt-1 text-warn">발신자 미확인, 항공사 앱에서 확인해 주세요</p>
    {step === 'time' ? <form className="mt-3" onSubmit={(e) => { e.preventDefault(); void answer('yes', time) }}>
      <label className="block font-semibold">항공사 앱에서 본 도착 시각
        <input type="datetime-local" required className="field mt-1.5" value={time} onChange={(e) => setTime(e.target.value)} /></label>
      <div className="mt-3 flex gap-2">
        <WaitButton type="submit" className="btn flex-1" busy={off} disabled={!time}>이 시각으로 계산</WaitButton>
        <button type="button" className="btn flex-1" disabled={off} onClick={() => setStep('ask')}>뒤로</button>
      </div>
    </form> : step === 'cancel' ? <div className="mt-3">
      <p>결항이면 기존 이동 제안이 취소돼요. 항공사 앱에서도 결항인가요?</p>
      <div className="mt-3 flex gap-2">
        <WaitButton className="btn flex-1" busy={off} onClick={() => void answer('yes')}>네, 결항이에요</WaitButton>
        <button type="button" className="btn flex-1" disabled={off} onClick={() => setStep('ask')}>뒤로</button>
      </div>
    </div> : <>
      <div className="mt-3 flex flex-wrap gap-2">
        {q.kind !== 'unclear' && <WaitButton className="btn flex-1" busy={off}
          onClick={() => q.kind === 'cancelled' ? setStep('cancel') : void answer('yes')}>맞아요</WaitButton>}
        {q.kind !== 'cancelled' && <button type="button" className="btn flex-1" disabled={off} onClick={() => setStep('time')}>
          {q.kind === 'unclear' ? '시각 입력' : '시각이 달라요'}</button>}
        <WaitButton className="btn flex-1" busy={off} onClick={() => void answer('no')}>아니에요</WaitButton>
      </div>
      <p className="mt-2 text-[13px] text-sub">답하기 전에는 일정에 반영하지 않아요.</p>
    </>}
  </section>
}

export function FlightQuestions({ questions = [], busy = false, onAnswer }: { questions?: FlightQuestion[]; busy?: boolean; onAnswer: AnswerFlight }) {
  return <>{questions.map(q => <Question key={q.id} q={q} busy={busy} onAnswer={onAnswer} />)}</>
}
