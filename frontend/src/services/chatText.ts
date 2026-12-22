// 루티 답변 글을 읽기 좋게 나눈다(#가독성 1단계). 서버 문구는 바꾸지 않고, 모르는 모양은 그대로 둔다.

export type Part = string | { href: string }
export interface Reply {
  lines: Part[][]       // 본문 줄(지도 주소는 링크로)
  notes: string[]       // 늘 같은 안내 문구: 카드 아래 작은 글씨
  details: string[][]   // 선택지 n의 비교 설명(번호 줄을 버튼으로 옮겼을 때만)
}

// 구글 지도 주소만 링크로 만든다(비슷한 이름의 다른 도메인은 글자 그대로)
const MAP = /https:\/\/(?:maps\.google\.com|(?:www\.)?google\.com\/maps)(?=[/?#]|\s|$)\S*/g
// 서버가 늘 붙이는 안내 문장과 정확히 같을 때만 아래로 옮긴다(비용·주의가 섞인 말은 본문에 둔다)
const NOTE = [
  /^외부 예약은 (?:하지 않아요|변경되지 않아요)\.$/,
  /^번호로 다른 대안을 고르거나 보류할 수 있어요\. 외부 예약은 변경되지 않아요\.$/,
  /^지도에서 확인한 값으로 입력해 주세요\. 예시 금액은 실제 요금과 다를 수 있어요\.$/,
  /^예제 데이터 · \S+$/,
  /^‘\d+번 대중교통으로’처럼 말하면 그 출발 시각 기준 탈 노선(?:과 시각)?을 다시 확인해요\.$/,
  /^‘대중교통으로’라고 하면 탈 노선(?:과 시각)?을 확인해요\.$/,
]
const isNote = (s: string) => NOTE.some((re) => re.test(s))
// 긴 줄은 문장 끝과 뜻이 바뀌는 항목 앞에서만 나눈다(값 안의 ' · '는 그대로)
const LONG = 70
const BREAK = /(?<=[가-힣)]\.) (?=\S)| · (?=운임 |갈 때 |가는 길 |‘)/

function links(line: string): Part[] {
  const out: Part[] = []
  let at = 0
  for (const m of line.matchAll(MAP)) {
    if (m.index > at) out.push(line.slice(at, m.index))
    out.push({ href: m[0] })
    at = m.index + m[0].length
  }
  if (at < line.length) out.push(line.slice(at))
  return out
}

/** 문장 끝에 이어 붙은 말하기 예시를 떼어 낸다: "… 예: 'A', 'B'", "… 'A' 또는 'B'라고 말씀해 주세요." */
export function sayExamples(text: string): { lead: string; examples: string[] } | null {
  const Q = `['‘][^'‘’]+['’]`
  const m = new RegExp(`^(.*?)\\s*(?:예: (${Q}(?:, ${Q})*)|예를 들어 (${Q})라고 (?:말씀|입력)해 주세요\\.|(${Q} 또는 ${Q})라고 말씀해 주세요\\.)$`).exec(text)
  if (!m?.[1]) return null
  const said = m[2] ?? m[3] ?? m[4]
  return { lead: m[4] ? m[1] + ' 골라 주세요.' : m[1], examples: [...said.matchAll(/['‘]([^'‘’]+)['’]/g)].map(e => e[1]) }
}

/** choices: 버튼으로 다시 보여 줄 선택지 라벨, index: 버튼이 ✓로 보일 선택.
 * 번호 줄의 라벨과 선택/보류가 버튼과 똑같을 때만 본문에서 뺀다 */
export function splitReply(text: string, choices?: string[], index?: number | null): Reply {
  const NUM = /^(\d+)\. (.+) · (선택|보류)$/
  const rows = text.split('\n').map((raw) => NUM.exec(raw)).filter((m) => m !== null)
  // 한 줄이라도 버튼과 다르면(라벨·선택 상태·개수) 번호 목록을 통째로 본문에 남긴다
  const same = !!choices && rows.length === choices.length && rows.every((m, n) =>
    Number(m[1]) === n + 1 && choices?.[n] === m[2] && (m[3] === '선택') === (n === index))
  if (!same) choices = undefined
  const lines: Part[][] = []
  const notes: string[] = []
  const details: string[][] = (choices ?? []).map(() => [])
  let owner = -1  // 바로 앞에서 버튼으로 옮긴 선택지(들여 쓴 비교 줄이 따라간다)
  for (const raw of text.split('\n')) {
    const picked = choices && NUM.exec(raw)
    if (picked) {
      const n = Number(picked[1]) - 1
      owner = n
      continue
    }
    if (owner >= 0 && /^ {2,}\S/.test(raw)) {
      details[owner].push(raw.trim())
      continue
    }
    owner = -1
    const pieces = raw.length > LONG && !/^(?:#{1,3}|[-•*])\s|\*\*/.test(raw) ? raw.split(BREAK) : [raw]
    for (const piece of pieces) {
      // '출처 … · 외부 예약은 하지 않아요.'처럼 줄 끝에 붙은 안내도 떼어 낸다
      const tail = piece.split(' · ')
      const cut = tail.findIndex((_, k) => k > 0 && isNote(tail.slice(k).join(' · ')))
      const body = cut > 0 ? tail.slice(0, cut).join(' · ') : piece
      if (cut > 0) notes.push(tail.slice(cut).join(' · '))
      if (isNote(body)) notes.push(body)
      else lines.push(links(body))
    }
  }
  return { lines, notes, details }
}
