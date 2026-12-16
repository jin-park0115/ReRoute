"""형태소 분석(Kiwi, Apache-2.0)으로 한 메시지를 읽는 층(#119). 없으면 None을 돌려주고 부르는 쪽이 정규식 규칙을 쓴다.

- 처음 쓸 때 한 번만 불러온다(서버를 켤 때가 아니라 첫 슬랙 메시지에서, 약 1초).
- 같은 글은 한 번만 분석한다(문장 나누기·부정·말투·지난 일·말한 사람이 같은 분석 결과를 같이 쓴다).
- REROUTE_NO_KIWI=1이면 설치돼 있어도 쓰지 않는다(정규식 규칙과 비교할 때).
"""

import os
import re
from dataclasses import dataclass
from functools import lru_cache

_KIWI = None
_TRIED = False


@dataclass(frozen=True)
class Tok:
    form: str
    tag: str
    start: int
    end: int


def _kiwi():
    global _KIWI, _TRIED
    if not _TRIED:
        _TRIED = True
        if os.getenv("REROUTE_NO_KIWI") != "1":
            try:
                from kiwipiepy import Kiwi
            except ImportError:  # 설치 안 됨 → 정규식 규칙
                _KIWI = None
            else:
                # 여러 낱말 사전(외국 인명·작품명 같은 고유명사 25만 개)만 끈다: 메모리 +550MB → +350MB. 일정 대화 분석은 같다
                _KIWI = Kiwi(num_workers=-1, load_multi_dict=False)
    return _KIWI


def available() -> bool:
    return _kiwi() is not None


@lru_cache(maxsize=4096)
def tokens(text: str) -> tuple[Tok, ...] | None:
    kiwi = _kiwi()
    if kiwi is None or len(text) > MAX_LEN:
        return None
    return tuple(Tok(t.form, t.tag, t.start, t.start + t.len) for t in kiwi.tokenize(text))


def reset() -> None:
    """테스트용: REROUTE_NO_KIWI를 바꾼 뒤 다시 정한다."""
    global _KIWI, _TRIED
    _KIWI, _TRIED = None, False
    tokens.cache_clear()


# 부정어: 안·못·없이(부사), 않다·말다(보조용언), 아니다(부정지정사), 없다(형용사)
_NEG = {("안", "MAG"), ("못", "MAG"), ("없이", "MAG"), ("않", "VX"), ("말", "VX"), ("아니", "VCN"), ("없", "VA")}
_LIGHT_NOUNS = {"생각", "계획", "마음", "맘", "일"}
_LIGHT_VERBS = {"하", "되"}


def negated(text: str, start: int, end: int) -> bool | None:
    """text[start:end] 낱말을 바로 앞뒤에서 부정하는지. Kiwi가 없으면 None.
    뒤: 조사·어미·접미사·의존명사(거·것)·가벼운 말(생각·계획, 하다·되다)은 건너뛰고 부정어를 만나면 부정.
    "-지"가 아닌 어미에서 절이 끝나면 멈춘다("취소하자 안 되겠다"의 안은 취소를 부정하지 않는다).
    앞: 바로 앞 낱말이 안·못이면 부정. "보자 아니 9시에"의 아니는 Kiwi가 부사(고쳐 말함)로 나눠 줘 부정이 아니다."""
    toks = tokens(text)
    if toks is None:
        return None
    before = [t for t in toks if t.end <= start]
    if before and (before[-1].form, before[-1].tag) in {("안", "MAG"), ("못", "MAG")} and start - before[-1].end <= 1:
        return True
    steps = 0
    for t in toks:
        if t.start < end:
            continue
        if (t.form, t.tag) in _NEG:
            return True
        if t.tag in ("EC", "EF") and t.form != "지":
            return False
        light = (t.tag[0] in "JE" or t.tag.startswith(("Z_", "XS")) or t.tag in ("ETM", "NNB", "VCP")
                 or (t.tag == "NNG" and t.form in _LIGHT_NOUNS) or (t.tag in ("VV", "VX") and t.form in _LIGHT_VERBS))
        if not light:
            return False
        steps += 1
        if steps > 6:
            return False
    return False


# 절 끝으로 보는 어미: 문장을 맺거나 이유·나열로 끊는 말. "-고"(나열)·"-지"(부정)·"-면"(조건)·"-게"·"-러"는 이어 읽는다
_CLAUSE_END_FORMS = {"자", "어", "아", "야", "대", "래", "네", "다", "요", "어요", "아요", "ᆯ게", "을게", "ᆫ대", "는대",
                     "ᆫ다", "는다", "지만", "는데", "ᆫ데", "은데", "니까", "으니까", "어서", "아서", "서", "던데", "구나"}
_PREDICATE = ("VV", "VA", "VX", "VCP", "VCN", "XSV", "XSA", "EP")


# 절을 나눌 때 뒤 절이 제 시각·날을 가져야 나눈다. 없으면("엄마 입원하셨어", "우리도 같이 볼래?") 앞 절에 붙여 지금처럼 읽는다
_TIMEISH = re.compile(r"\d{1,2}\s*(?:시|분)|(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|열한|열두)\s*시|반에|"
                      r"오늘|내일|낼|모레|글피|어제|[월화수목금토일]요일|주말|아침|점심|저녁|밤|새벽|오전|오후")
MAX_LEN = 500  # 이보다 긴 글은 분석하지 않고 정규식 규칙으로(긴 글을 일부러 보내 느리게 만드는 것 막기)


def clause_starts(text: str) -> list[int] | None:
    """마침표 없는 메시지의 절 시작 위치들("8시로 하자 난 10시에 잘게" → 하자 뒤). Kiwi가 없으면 None.
    용언 뒤 절 끝 어미 + 띄어쓰기에서 끊되, 뒤 절이 제 용언과 제 시각·날을 가질 때만 끊는다.
    "보자 아니 9시에"처럼 고쳐 말하는 아니로 시작하면 같은 말로 본다."""
    toks = tokens(text)
    if toks is None:
        return None
    ends = [i for i, t in enumerate(toks[:-1])
            if t.tag in ("EC", "EF") and t.form in _CLAUSE_END_FORMS and i > 0 and toks[i - 1].tag in _PREDICATE
            and toks[i + 1].start > t.end and not text[t.end:toks[i + 1].start].strip()
            and toks[i + 1].tag != "VX"  # "미뤄 볼게"·"해 줘": 보조용언은 같은 절
            and not (toks[i + 1].form == "하" and toks[i + 1].tag in ("VV", "XSV"))  # "미루자 하면": 전한 말
            and toks[i + 1].form not in ("아니", "아냐", "아니다")]  # "보자 아니 9시에": 고쳐 말함
    starts = []
    for k, i in enumerate(ends):
        stop = ends[k + 1] if k + 1 < len(ends) else len(toks) - 1
        tail = toks[i + 1:stop + 1]
        piece = text[tail[0].start:tail[-1].end]
        # 뒤 절에 동사가 있어야 절이다("땡기자 6시로", "당기자 11시 어때"는 앞에 붙은 말), 제 시각·날이 있어야 따로 읽을 까닭이 있다
        if any(t.tag in ("VV", "XSV") or t.tag.startswith("VV-") for t in tail) and _TIMEISH.search(piece):
            starts.append(tail[0].start)
    return starts


def mood(text: str) -> str | None:
    """마지막 맺음말로 본 말투: "propose"(묻는 말: -ㄹ까·-니·-나), "decide"(-자), None(모름 또는 Kiwi 없음)."""
    toks = tokens(text)
    if not toks:
        return None
    ends = [t for t in toks if t.tag in ("EF", "EC")]
    if not ends:
        return None
    last = ends[-1].form
    if last in ("ᆯ까", "을까", "ᆯ까요", "을까요", "니", "냐", "ᆫ가", "은가", "는가"):  # "-ㄹ래"는 "난 잘래"도 돼서 뺀다
        return "propose"
    if last in ("자", "읍시다", "ᆸ시다"):
        return "decide"
    return None


def past(text: str) -> bool | None:
    """지난 일을 말하는 맺음인지: 마지막 용언에 과거 '-었-'이 붙고 맺음말로 끝남("일찍 도착했어"). Kiwi 없으면 None."""
    toks = tokens(text)
    if not toks:
        return None
    for i in range(len(toks) - 1, 0, -1):
        if toks[i].tag == "EF":
            return toks[i - 1].tag == "EP" and toks[i - 1].form in ("었", "았", "였", "ᆻ")
    return False


def self_subject(text: str) -> bool | None:
    """문장 첫 말이 말한 사람 자신(나·저 대명사)인지. Kiwi 없으면 None."""
    toks = tokens(text)
    if not toks:
        return None
    first = toks[0]
    return first.tag == "NP" and first.form in ("나", "저", "내", "제")

