// 서버가 근거로 남긴 문장에서 사용자가 볼 필요 없는 출처·조회 시각·내부 기준 표기를 걷어낸다. 수치는 바꾸지 않는다.

/** '강수 확률 85% ≥ 기준 60%' → '강수 확률 85% (주의 기준 60%)' */
export const plainEvidence = (text: string) => text.replace(/ ≥ (?:내부 )?기준 ([^\s,]+)/g, ' (주의 기준 $1)')

/** '산책 · 제주시 Open-Meteo 12/22 15:00 조회 기준 강수 확률 최대 85% · … · 17:00 후보' → '산책 · 비 올 확률 85%' */
export function plainReason(text: string) {
  const slack = /^Slack 합의 · (.+?) · Slack (.+?) \/ 앱 (.+?)(?: · 앱 기준일 [\d-]+)?$/.exec(text)
  if (slack) return `${slack[1]} · Slack 대화에서는 ${slack[2]} (지금 일정 ${slack[3]})`
  const rain = /^(.+?) · [^·]*Open-Meteo[^·]*조회 기준 강수 확률 최대 (\d+)%(.*)$/.exec(text)
  const move = /^승인 대기 중인 이동 대안 · (.+?) · 환승 (\d+)회$/.exec(text)
  if (move) return `고를 수 있는 이동 방법이 있어요 · ${move[1]} · ${move[2] === '0' ? '환승 없음' : `환승 ${move[2]}회`}`
  if (!rain) return plainEvidence(text).replace(/ 도착 후 이동 시간 미확인$/, ' 도착 후 이동 시간은 아직 몰라요')
  const wind = /(풍속|돌풍) ([\d.]+m\/s)/.exec(rain[3])
  return [rain[1], `비 올 확률 ${rain[2]}%`, wind && `${wind[1]} ${wind[2]}`].filter(Boolean).join(' · ')
}

const WARNING: Record<string, string> = {
  '체크인 마감 초과': '도착하면 체크인이 끝나 있어요', '픽업 시각 초과': '도착 전에 픽업 시각이 지나요', '약속 시각 초과': '도착 전에 약속 시각이 지나요',
  '입장 시각 초과': '도착 전에 입장 시각이 지나요', '연결편 출발 시각 초과': '도착 전에 연결편이 떠나요', '조정 필요': '시간을 맞추기 어려워요',
  '도착과 동시 · 이동 확인': '도착 시각과 같아요. 이동 시간을 확인해 주세요', '결항 · 예약 확인': '비행기가 결항돼서 이 예약도 확인이 필요해요',
}
/** 항공편 변경으로 일정마다 붙는 짧은 주의 */
export const plainWarning = (text: string) => WARNING[text]
  ?? text.replace(/^(\S+(?: 출발)?)까지 (\d+)분 · 이동 확인$/, '도착 후 $1까지 $2분이에요. 이동 시간을 확인해 주세요')

/** Slack 근거 줄: 대화방 이름과 시간대 표기를 빼고 날짜를 짧게 */
export const plainSlackEvidence = (text: string) => text
  .replace(/^#.+? · (?=\S)/, '').replace(' (Asia/Seoul)', '').replace(/\b\d{4}-(\d\d)-(\d\d)\b/g, '$1/$2')

/** 받침에 맞는 조사: '20:30(으)로' → '20:30으로', '숙소을(를)' → '숙소를'. 시각은 정각이면 '시', 아니면 '분'으로 읽는다 */
export function josa(text: string) {
  const PAIR: Record<string, [string, string]> = { '(으)로': ['으로', '로'], '을(를)': ['을', '를'], '이(가)': ['이', '가'], '은(는)': ['은', '는'], '와(과)': ['과', '와'] }
  return text.replace(/(\(으\)로|을\(를\)|이\(가\)|은\(는\)|와\(과\))/g, (mark, _m, at: number) => {
    const before = text.slice(0, at).replace(/\([^()]*\)$/, '').replace(/['’"”\s]+$/, '')
    const [closed, open] = PAIR[mark]
    const clock = /\d{1,2}:(\d\d)$/.exec(before)
    const last = before.at(-1) ?? ''
    const code = last.charCodeAt(0) - 0xac00
    // 받침 번호(8 = ㄹ). 한글도 숫자도 아니면 받침 없는 쪽으로 읽는다
    const final = clock ? (clock[1] === '00' ? 0 : 4) : code >= 0 && code < 11172 ? code % 28
      : { 0: 21, 1: 8, 3: 16, 6: 1, 7: 8, 8: 8 }[last] ?? 0
    return final && !(mark === '(으)로' && final === 8) ? closed : open
  })
}

/** 루티 답변: 한 줄에 이어 붙은 영향 일정을 목록으로 풀고 내부 번호와 어색한 조사를 다듬는다. 시각·금액·판정은 바꾸지 않는다 */
export function plainReply(text: string) {
  return josa(text).split('\n').map(line => line
    .replace(/^시연 기록 · (.+)$/, '$1 (체험용 예시)')
    .replace(/^승인 적용$/, '앱 일정에 반영했어요.')
    .replace(/^제안 \S+ 거절\([^()]*\), 기존 일정 유지(?: · (.+?) 선택\(([\d,]+원), (\d\d:\d\d) 숙소 도착 예상\))?$/, (_, ride?: string, cost?: string, at?: string) => ride
      ? josa(`${ride}을(를) 더 좋아한다고 기억할게요. ${cost}, 숙소에는 ${at}쯤 도착해요. 기존 일정과 예약은 그대로예요.`)
      : '추천을 받지 않았어요. 기존 일정과 예약은 그대로예요.')
    .replace(/업체에 아래 문자를 보낼게요\(시연용 모의 발송, 실제로 보내지 않아요\)\./, '업체에 보낼 문의를 적어 둘게요. 실제로 보내지는 않아요.')
    .replace('업체 변경 요청을 시연용 모의 발송으로 기록했어요.', '업체에 보낼 변경 요청을 적어 뒀어요.')
    .replace('업체에 다시 요청하는 것을 시연용 모의 발송으로 기록했어요.', '업체에 다시 보낼 요청을 적어 뒀어요. 실제로는 보내지 않았어요.')
    .replace('업체 문의를 시연용으로 기록했어요. 실제 발송은 없으며', '업체에 보낼 문의를 적어 뒀어요. 실제로는 보내지 않았고')
    .replace('렌터카 문의는 시연용으로만 기록하고 실제로 보내지 않아요.', '렌터카 업체에 보낼 문의도 적어 둘게요. 실제로 보내지는 않아요.')
    .replace(/ 이동 제안\([^()]*\)이 /, ' 이동 제안이 ')
    .replace(/ 추천할 이동편은 아직 정하지 못했어요\. 이동 대안을 물어봐 주세요\.$/, '\n어떻게 이동할지는 아직 정하지 못했어요. 이동 방법이 궁금하면 물어봐 주세요.')
    .replace(/ 영향 있는 일정: (.+?)\.(?=\n|$)/, (_, names: string) => '\n영향 받는 일정이에요.\n- ' + names.split(', ').join('\n- '))
    .replace(/ 확인할 일정은 ((?:[^,(]+\([^()]*\)(?:, )?)+)이에요\./, (_, names: string) => '\n확인할 일정이에요.\n'
      + [...names.matchAll(/([^,(]+)\(([^()]*)\)(?:, )?/g)].map(m => `- ${m[1].trim()}: ${plainWarning(m[2])}`).join('\n') + '\n')
    .replace(/\n +/g, '\n')).join('\n')
}

/** 이동 방법 설명에서 카드에 이미 적힌 금액·환승·도착 시각의 되풀이를 빼고 추천 이유만 남긴다 */
export function plainAlternative(reason: string) {
  const WHY: Record<string, string> = { '가장 빠른 도착': '가장 빨리 도착해요', '최저 비용': '가장 저렴해요', '같은 거절 사유 2회 이상, 직접 선택한 대안 우선': '전에 직접 고른 방법이에요' }
  const why = / · 추천\((.+)\)$/.exec(reason)
  return [
    why && (WHY[why[1]] ?? why[1].replace(/^선호 이동 수단\((.+)\)?$/, '좋아하는 이동 수단이에요')),
    (why ? reason.slice(0, why.index) : reason).replace(/^조건 충족 · -?[\d,]+원 · 환승 \d+회 · \d\d:\d\d 도착(?:, )?/, '').replace(/ · 조건 충족(?= · |$)/, '')
      .replace(/예산 초과\((-?[\d,]+원) > (-?[\d,]+원)\)/g, '$1이라 예산 $2을 넘어요'),
  ].filter(Boolean).join(' · ')
}
