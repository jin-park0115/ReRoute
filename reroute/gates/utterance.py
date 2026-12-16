"""한 메시지를 읽는 공통 층(#119): 문장 나누기, 부정 판정, 말한 사람, 원문 인용 구간.

감지 규칙(schedule_change)과 동행 채널 필터(channel_filter)는 메시지 전체를 한 덩어리로 보지 않고 이 층을 거친다.
- 문장: "저녁 약속은 8시로 하자. 난 10시에 자러 갈게"의 10시가 약속 시각에 섞이지 않게
- 부정: "취소 안 했어"·"확정 아님"·"결항 아니래"·"안 아파"를 낱말 목록 대신 한 규칙으로
- 말한 사람: "나 8시에 친구 만나"(말한 사람 혼자의 일), "민수는 비행기 연착이래"(다른 사람의 일)
- 인용: 원문에서 연속으로 잘라 낸 짧은 구간만. 채점기(eval/grade.py)가 원문에 있는지 대조한다
"""

import re
from dataclasses import dataclass
from itertools import pairwise

from reroute.gates import morph

# 문장 끝: 마침표·물음표·느낌표·물결·줄바꿈·말줄임, 그리고 "ㅋㅋ"·"ㅠㅠ" 같은 웃음·울음 뒤의 띄어쓰기
_BREAK = re.compile(r"(?:[.!?\n…]|~(?=\s|$))+\s*|(?<=[ㅋㅎㅠㅜ]{2})\s+")  # "7~8시"의 ~는 끝이 아니다


@dataclass(frozen=True)
class Sentence:
    text: str
    start: int  # 원문에서의 위치


def sentences(text: str) -> list[Sentence]:
    """원문 위치를 가진 문장들. 빈 문장은 뺀다. 문장 부호로 나눈 뒤, Kiwi가 있으면 마침표 없는 절 끝에서도 나눈다
    ("저녁 약속 8시로 하자 난 10시에 잘게" → 두 문장)."""
    out, pos = [], 0
    for m in _BREAK.finditer(text):
        if text[pos:m.start()].strip():
            out.append(Sentence(text[pos:m.end()].rstrip(), pos))
        pos = m.end()
    if text[pos:].strip():
        out.append(Sentence(text[pos:], pos))
    return [piece for s in out for piece in _clauses(s)]


def _clauses(s: Sentence) -> list[Sentence]:
    cuts = morph.clause_starts(s.text)
    if not cuts:
        return [s]
    bounds = [0, *cuts, len(s.text)]
    return [Sentence(s.text[a:b].rstrip(), s.start + a) for a, b in pairwise(bounds) if s.text[a:b].strip()]


# 낱말 바로 뒤에서 그 낱말을 부정하는 말: "취소 안 했어", "취소할 생각 없어", "확정된 거 아니야", "결항 아니래",
# "지연 없이", "미루지 말고", "확정 아님"
_NEG_AFTER = re.compile(
    r"\s*(?:은|는|이|가|도|을|를|이랑|하고)?\s*"
    r"(?:(?:할|하는|한|된|될|되는|하진|되진|하지|되지|하기|된\s*건|한\s*건)\s*)?"
    r"(?:(?:생각|계획|맘|마음|거|건|것|게|건가|일)\s*(?:은|는|도|이|가)?\s*)?"
    r"(?:안\s*(?:했|해|하|됐|돼|될|할|된|되)|않|말(?:고|자|아|어|구)|마(?![가-힣])|아니|아냐|아님|없)")
# 낱말 바로 앞의 부정: "안 아파", "안 미뤄", "못 가"(못 가는 건 사정이라 여기서는 안·안 해만)
_NEG_BEFORE = re.compile(r"(?<![가-힣])안\s*$")


def negated(text: str, start: int, end: int) -> bool:
    """text[start:end] 낱말을 바로 앞뒤에서 부정하는지. Kiwi가 있으면 품사로("확정까진 아님", "취소 못 해"),
    없으면 정해 둔 끝말 정규식으로."""
    by_morph = morph.negated(text, start, end)
    if by_morph is not None:
        return by_morph
    return bool(_NEG_AFTER.match(text, end) or _NEG_BEFORE.search(text[max(0, start - 3):start]))


# 말한 사람 자신이 문장의 주어: "나 …", "난 …", "저도 …"
_SELF = re.compile(r"^\s*(?:나|난|내가|나도|나는|저|전|제가|저도|저는)(?![가-힣])")


def self_subject(sentence: str) -> bool:
    return bool(_SELF.match(sentence) or morph.self_subject(sentence))


_LONG_NUMBER = re.compile(r"\d[\d\s.\-]{4,}\d")  # 번호·계좌 같은 긴 숫자는 인용에 넣지 않는다


def quote_in(original: str, candidate: str | None) -> str | None:
    """인용 후보를 원문에 실제로 있는 연속 구간으로 맞춘다. 원문 전체와 같으면 앞 낱말을 덜어 더 짧게.
    맞출 수 없으면 None(인용 없이 둔다: 원문에 없는 글을 근거로 대지 않는다)."""
    if not candidate:
        return None
    words = candidate.split()
    whole = original.strip()
    n = len(words)
    for size in range(n, 0, -1):  # 원문에 있는 가장 긴 구간. 길이가 같으면 뒤쪽(시각·동사 쪽)
        for i in range(n - size, -1, -1):
            part = " ".join(words[i:i + size])
            if part in original and not _LONG_NUMBER.search(part) and (part != whole or size == 1):
                return part
    return None
