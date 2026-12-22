import { Clock3, Info } from 'lucide-react'
import { sayExamples, type Part } from '../../services/chatText'
import { Emphasis } from './Emphasis'
import type { ChatMessage } from '../../types/records'

// 저장된 예전 답변은 모든 인용이 원문과 일치할 때만 중복 표기를 걷어낸다.
export function displayReply({ text, citations }: ChatMessage) {
  const intro = '여행 자료에서 찾은 근거예요. 이 일정에 맞는 판단은 화면의 계산 결과를 따라 주세요.'
  if (!citations?.length || !text.startsWith(intro)) return text
  const prefix = [intro, ...citations.map(c => `• "${c.quote}" (${c.label})`)].join('\n')
  if (text !== prefix && !text.startsWith(prefix + '\n')) return text
  const facts: string[] = []
  let topic = ''
  let heading = ''
  for (const c of citations) {
    const category = /^FK-([^-]+)/.exec(c.source_record_id)?.[1]
    if (category && topic && category !== topic) continue
    if (category) topic = category
    const section = c.label.startsWith('ReRoute 예제') ? '예시 기준' : category ? '참고 사항' : ''
    if (section && heading !== section) facts.push('## ' + section)
    heading = section
    facts.push(section ? '- ' + c.quote : c.quote)
  }
  const tail = text.slice(prefix.length)
  if (tail === '\n예약 메일 시각은 예약할 때 기준이에요. 그 뒤 바뀐 일정은 화면에서 확인해 주세요.') {
    facts.push('예약 메일은 예약할 때 기준이에요. 최신 일정은 내 일정에서 확인해 주세요.')
  } else {
    facts.push('이번 여행에 적용되는 계산 결과는 내 일정에서 확인해 주세요.' + tail)
  }
  return facts.join('\n')
}

const bookingReminder = '예약 메일은 예약할 때 기준이에요. 최신 일정은 내 일정에서 확인해 주세요.'
const scheduleReminder = '이번 여행에 적용되는 계산 결과는 내 일정에서 확인해 주세요.'
const lateArrival = '체크인 마감 시각을 넘겨 연락 없이 도착하면 노쇼(당일 취소)로 처리돼 객실이 취소되거나 위약금이 생길 수 있으니 마감 전에 늦은 체크인을 숙소에 알린다.'

export function prepareReply(message: ChatMessage) {
  const text = displayReply(message)
  const reminder = text.split('\n').at(-1)
  if (!message.citations?.length || (reminder !== bookingReminder && reminder !== scheduleReminder)) {
    return { text }
  }
  const booking = reminder === bookingReminder
  const lines = text.slice(0, -reminder.length).trimEnd().split('\n')
  const match = /^체크인: (\d+월 \d+일) (\d\d:\d\d)~(\d\d:\d\d) \(\3 이후 체크인 불가\)$/.exec(lines[0])
  const source = message.citations.find(c => c.quote === lines[0] && c.label.includes('예약 당시 기준'))
  let checkin
  if (booking && match && source) {
    const [, date, start, end] = match
    const hotel = /^(.{1,40}) 예약 메일, 예약 당시 기준$/.exec(source.label)?.[1]
    const [hour, minute] = end.split(':').map(Number)
    const period = hour === 0 ? '밤' : hour < 12 ? '오전' : hour < 18 ? '오후' : hour < 22 ? '저녁' : '밤'
    const time = hour === 0 || hour >= 24 ? end : period + ' ' + (hour % 12 || 12) + '시' + (minute ? ' ' + minute + '분' : '')
    checkin = { hotel, time, range: date + ' · ' + start + ' ~ ' + end }
    lines.shift()
  }
  const body = lines.map(line => line === '- ' + lateArrival && message.citations?.some(c => c.quote === lateArrival)
    ? '- 늦을 것 같다면 마감 전에 숙소에 연락하세요.\n- 연락 없이 마감을 넘기면 노쇼로 처리돼 객실이 취소되거나 위약금이 생길 수 있어요.'
    : line)
  return {
    checkin,
    text: body.join('\n'),
    booking,
    steps: [booking ? '최신 일정은 내 일정에서 확인해 주세요.' : reminder],
  }
}

// HTML과 임의 링크는 해석하지 않고, 검증된 지도 링크만 활성화한다.
function Inline({ parts }: { parts: Part[] }) {
  return parts.map((part, k) => typeof part === 'string'
    ? <Emphasis key={k} text={part} />
    : <a key={k} href={part.href} target="_blank" rel="noopener noreferrer" className="underline underline-offset-4">지도에서 보기</a>)
}

function Items({ items }: { items: Part[][] }) {
  return <ul className="list-disc space-y-2 pl-5 marker:text-mute">{items.map((parts, i) => <li key={i}><Inline parts={parts} /></li>)}</ul>
}

/** 한 덩어리로 온 긴 문단은 첫 문장을 앞세우고 나머지 문장을 항목으로 나눈다. 글자는 바꾸지 않는다 */
export function splitLong(lines: Part[][]): Part[][] {
  return lines.flatMap(parts => {
    const text = parts.length === 1 && typeof parts[0] === 'string' ? parts[0] : ''
    if (text.length < 90 || /^(#{1,3}|[-•*]|\d+[.)])\s/.test(text)) return [parts]
    const [lead, ...rest] = text.split(/(?<=[요다까][.!?]) +/)
    return rest.length < 2 ? [parts] : [[lead], ...rest.map(t => ['- ' + t])]
  })
}
const SHOWN = 4 // 목록은 여기까지 먼저 보이고 나머지는 펼쳐 본다

export function ReplyBody({ lines: raw, booking, checkin, onExample }: {
  lines: Part[][]
  onExample?: (text: string) => void
  booking?: boolean
  checkin?: ReturnType<typeof prepareReply>['checkin']
}) {
  const lines = splitLong(raw)
  const blocks: (React.ReactElement | Part[][] | { heading: string; items: Part[][] })[] = []
  const lead = lines.findIndex(parts => parts.length > 0)
  if (checkin) blocks.push(
    <div key="checkin" className="space-y-1">
      <p className="text-[17px] font-bold">{checkin.hotel && checkin.hotel + ' '}체크인은 <strong>{checkin.time}까지</strong> 가능해요.</p>
      <p className="flex items-center gap-2 tabular-nums"><Clock3 aria-hidden size={16} className="text-icon" />{checkin.range}</p>
      <p className="text-sm text-sub">예약 당시 기준</p>
    </div>
  )
  else if (booking) blocks.push(<p key="as-of" className="mb-1 text-sm text-sub">예약 당시 기준</p>)
  let items: Part[][] | undefined
  for (const [i, parts] of lines.entries()) {
    const first = parts[0]
    const marker = typeof first === 'string' && /^(#{1,3}|[-•*])\s+/.exec(first)
    const content = marker ? [String(first).slice(marker[0].length), ...parts.slice(1)] : parts
    if (marker && !marker[1].startsWith('#')) {
      if (!items) {
        items = []
        blocks.push(items)
      }
      items.push(content)
    } else {
      items = undefined
      const say = parts.length === 1 && typeof first === 'string' && sayExamples(first)
      if (say) {
        blocks.push(<div key={i}>
          <p><Inline parts={[say.lead]} /></p>
          <ul aria-label="이렇게 말해 보세요" className="mt-2.5 flex flex-wrap gap-2">{say.examples.map(e => <li key={e}>{onExample
            ? <button type="button" onClick={() => onExample(e)} className="min-h-11 rounded-2xl border border-field bg-white px-3.5 py-2 text-left text-[15px] font-medium leading-snug hover:bg-surface">{e}</button>
            : <span className="block rounded-2xl bg-chip px-3.5 py-2 text-[15px] leading-snug">{e}</span>}</li>)}</ul>
        </div>)
        continue
      }
      if (first === '## 예시 기준' || first === '## 참고 사항') {
        items = []
        blocks.push({ heading: first.slice(3), items })
        continue
      }
      if (parts.length) blocks.push(marker
        ? <h3 key={i} className="flex items-center gap-1.5 font-bold"><Info aria-hidden size={16} className="shrink-0 text-icon" /><Inline parts={content} /></h3>
        : <p key={i} className={!checkin && i === lead && (booking !== undefined || lines.length > 1) && String(first).length <= 65 ? "mb-1 text-[17px] font-bold leading-snug" : undefined}><Inline parts={content} /></p>)
    }
  }
  return <div className="space-y-4 text-pretty text-base leading-[1.65] break-keep [overflow-wrap:anywhere] [&_h3]:mb-1.5">
    {blocks.map((block, k) => Array.isArray(block)
      ? <div key={`list-${k}`}>
          <Items items={block.length > SHOWN + 1 ? block.slice(0, SHOWN) : block} />
          {block.length > SHOWN + 1 && <details className="fold"><summary>{block.length - SHOWN}개 더 보기</summary><Items items={block.slice(SHOWN)} /></details>}
        </div>
      : 'heading' in block
        ? booking && block.items.length > 0 && block.items.every(parts =>
            parts.length === 1 && typeof parts[0] === 'string' && /^(도착 후 출구까지 위탁 수하물이|제주공항에서는 도착층 5번 게이트)/.test(parts[0]))
          ? <details key={k} className="text-sm text-sub">
              <summary className="cursor-pointer py-2">{block.heading}</summary>
              {block.items.map((parts, i) => <p key={i}><Inline parts={parts} /></p>)}
            </details>
          : <section key={k} className="rounded-2xl bg-[#f4f7f7] p-4">
            <h3 className="flex items-center gap-1.5 text-sm font-bold text-sub">
              <Info aria-hidden size={16} />알아두세요
            </h3>
            {block.heading === '예시 기준' && <p className="mb-1.5 text-[13px] text-sub">일반적인 기준이에요. 예약한 곳의 규정을 확인해 주세요.</p>}
            <ul className="list-disc space-y-2 pl-5 marker:text-mute">
              {block.items.map((parts, i) => <li key={i}><Inline parts={parts} /></li>)}
            </ul>
          </section>
        : block)}
  </div>
}
