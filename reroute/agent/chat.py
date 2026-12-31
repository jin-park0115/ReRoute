"""여행 비서 챗봇 1단계 (#33). AI는 말을 해석(Intent)만 하고, 답·실행은 코드가 한다.

- 상태 질문은 여행 상태에서 코드가 문장을 만든다(근거 없는 주장 0건).
- 바꾸는 명령(승인·거절·옵션)은 확인 카드만 만든다. 실행은 서버가 [바꾸기]를 받은 뒤 기존 경로로.
- 녹화가 없어 AI가 해석하지 못하면(cached의 CacheMiss 등) 정해진 말만 키워드 규칙으로 해석한다.
"""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, create_model

from reroute.agent import agent, gmail_priority, tools_read
from reroute.agent.cache import CacheMiss
from reroute.agent.chat_extract_fix import checked_bag, delay_minutes
from reroute.agent.chat_impact import baggage_pickup, hotel_slack, rental_status
from reroute.gates.citations import verify_citations
from reroute.knowledge.search import is_knowledge_question, search_failure_knowledge
from reroute.tools import calc, clock, policy, resolve, schedule, weather
from reroute.tools.timeutil import add_minutes, as_utc, parse_aware
from reroute.types import Item, TripState

Kind = Literal["status", "approve", "reject", "answer", "option", "edit", "add", "ask", "booking_card", "self_delay", "out_of_scope", "unclear"]


class Intent(BaseModel):
    """사용자 말 한 줄의 해석. 값 검사는 실행하는 코드가 한다."""
    kind: Kind
    item_id: str | None = None         # status: 물어본 일정
    alternative_id: str | None = None  # approve: 사용자가 고른 대안
    reason: policy.Reason | None = None  # reject: 거절 사유
    field: str | None = None           # answer: 질문 항목(예: traveler.checked_bag)
    name: str | None = None            # option: 옵션 이름
    # answer·option 값. 타입을 꼭 정한다: Any면 스키마에 type이 없어 OpenAI가 400으로 거부(실제 모델에서만 드러남)
    value: bool | int | str | list[str] | None = None
    minutes: int | None = None         # edit: 늦추면 +, 당기면 - / self_delay: 사용자가 늦는 분(모르면 None)
    at: str | None = None              # edit·add: 새 시각(ISO, 여행 시간대)
    title: str | None = None           # add: 새 일정 이름
    query: str | None = None           # ask: 검색어(핵심 낱말 몇 개)


CHAT_TIMEOUT = 15  # 초. 유료 해석 한 번이 서버 잠금을 잡는 최대 시간(재시도 없음)
# 대기 제안을 가리키는 말(#228). '그쪽은 사람이 많을까?'처럼 장소를 가리키는 '그쪽'은 빼고 '그쪽으로'만. 흔한 어미(할까·괜찮·그래서)는 제안과 무관한 문장에도 나와서 넣지 않는다
APPROVISH = re.compile(r"제안|그걸|그거로|그쪽으로|승인|거절|싫어|별로|오케이|ㅇㅋ|면\s*(?:그대로\s*)?진행")  # '괜찮으면 진행해줘'(상재 #242 리뷰)
SHORT_ANSWER = re.compile(r"(?:응|네|예|아니(?:요)?|그쪽(?:으로)?|(?:그래|괜찮아|됐어|글쎄|좋아)(?:요)?)[\s.!?~]*")


def _about_pending(text: str, state: TripState) -> bool:
    """승인·거절 비슷한 말이거나 대안 이름(택시 등)을 말했으면 대기 제안 이야기로 본다."""
    names = [a["name"] for a in state.alternatives if a.get("name")]
    return bool(APPROVISH.search(text) or SHORT_ANSWER.fullmatch(text.strip())
                or any(n.replace(" ", "") in text.replace(" ", "") or (len(w := n.split()[0]) > 1 and w in text) for n in names))


HELP = "무엇을 도와드릴까요? 예: '렌터카 어떻게 됐어?', '택시로 해줘', '그 제안 싫어, 너무 비싸', '예산 3만 원으로'"
OUT_OF_SCOPE = "이 여행 일정과 관련된 것만 도와드릴 수 있어요."
OPTION_LABEL = {"max_extra_cost": "추가 비용 한도", "max_transfers": "환승 횟수 한도"}
STATUS_KO = {"booked": "예약대로", "at_risk": "영향 있음", "rescheduled": "변경됨", "unresolved": "미해결",
             "cancelled": "취소됨"}


# --- 해석 ---

DAYS = {"오늘": 0, "내일": 1, "모레": 2}
FLIGHT = r"(비행기|항공편|비행편|항공권|항공기)"
# 대체 항공편 카드를 찾는 말. 확실한 말만 규칙으로(AI 0회), 나머지 애매한 말은 AI가 해석한다.
# '예약준비카드'는 #134 서버 테스트가 쓰는 말이라 남긴다.
EDGE = r"편(?!의|지|안|하|리|집|견)"  # '다른 편의점'의 편은 항공편이 아니다
BOOKING_CARD = (rf"예약\s*준비\s*카드|대체\s*(항공)?편|대체\s*{FLIGHT}|다른\s*({FLIGHT}|{EDGE})|딴\s*({FLIGHT}|{EDGE})|"
                rf"(이|그)\s*({FLIGHT}|{EDGE})\s*말고|{FLIGHT}\S*\s*(다시|새로)\s*(예약|끊|잡|구)|"
                rf"{FLIGHT}\S*\s*(바꾸|바꿀|바꿔|변경|갈아)|다음\s*({FLIGHT}|{EDGE})\S*\s*(있|알아|찾|타|예약)")
PRICE_QUESTION = r"왜|얼마|어째서|차이"
STOP = r"지\s*(마|말(?!고))"  # 금지 명령(하지 마·바꾸지 말아)은 바꾸는 말이 아니다. '타지 말고 리무진'의 말고는 고르는 말(진 #179 리뷰)
UNSURE = rf"안\s*(하|해|함|돼|될)|못|없|(으|다|되|하)면|{STOP}"  # 승인처럼 끝나도 이 말이 있으면 애매하다
# 대체편을 말해도 이 말이 있으면 카드 조회가 아니라 승인·거절·근거 질문·상태 조회다(상재 리뷰 #146)
NOT_BOOKING_CARD = r"승인|거절|싫|별로|안\s*할|비싸|수수료|규정|요금|비용|얼마|됐어|됐나|됐니|상태"
CLOCK = clock.CLOCK


def _clock_at(text: str, base: datetime, m: re.Match | None = None) -> str | None:
    """'내일 오후 3시', '21시 30분' → 여행 시간대 ISO. 날짜 말이 없으면 base의 날짜. m: 이미 고른 시각."""
    m = m or clock.find(text)
    if not m or (said := clock.hour24(m)) is None:
        return None
    day = next((d for w, d in DAYS.items() if w in text), 0)
    return clock.on((base.replace(hour=12) if day else base) + timedelta(days=day), said, named=day > 0).isoformat()


def halves(text: str, at: str, state: TripState, item: Item | None, now: datetime | None) -> list[datetime]:
    """오전·오후를 말하지 않은 '1시 30분'이 될 수 있는 시각들. 하나면 그 시각이고, 둘이면 물어봐야 한다.
    '13시'·앞으로 올 '09:30'처럼 분명하면 빈 목록(읽은 그대로 쓴다)."""
    text, said = clock.plain(text), parse_aware(at).astimezone(ZoneInfo(state.tz))
    m = clock.find(text, said.hour)
    if not m or m[1] or not 1 <= int(m[2]) <= 11:
        return []
    hour = int(m[2])
    if said.hour % 12 != hour:
        return []
    both = [said.replace(hour=hour), said.replace(hour=hour + 12)]
    # "오전 10시에서 2시로"의 오전은 옛 시각의 말이다: 다른 시각과 거기 붙은 말은 빼고 본다
    words = re.sub(rf"(?:아침|점심|낮)?\s*{CLOCK}", lambda c: c[0] if c.end() == m.end() else " ", text)
    if m[2][0] == "0" and as_utc(both[0]) > as_utc(_today(state, now)) and not re.search(r"오후|저녁|밤|점심", words):
        return []  # "09:30"은 오전이다. 이미 지났거나 저녁이라고 했으면 아래에서 21:30을 본다
    if re.search(r"오전|새벽|아침", words):
        return both[:1]
    if re.search(r"오후", words) or ("저녁" in words and 5 <= hour <= 9) or (re.search(r"점심|낮", words) and hour <= 3):
        return both[1:]
    opens, closes = getattr(item, "opens", None), getattr(item, "closes", None)
    if item is None or item.type != "rental" or getattr(item, "open_24h", False):
        opens = closes = None
    # 이미 지난 시각이나 렌터카 영업시간 밖은 뜻했을 리 없다
    ahead = [x for x in both if as_utc(x) > as_utc(_today(state, now))] or both[1:]
    ahead = [x for x in ahead if (not opens or f"{x:%H:%M}" >= opens) and (not closes or f"{x:%H:%M}" <= closes)] or ahead
    old = _item_at(item.id, state) if item else None  # "9시로 미뤄줘"인데 원래가 20:45면 09:00이 아니라 21:00이다
    return [x for x in ahead if not old or not clock.against(text, x, old)] or ahead


def ask_half(text: str, name: str, both: list[datetime], intent: Intent | None = None, pos: int | None = None) -> dict[str, Any]:
    """'오전인가요, 오후인가요?' 답을 들으면(half_answer) 읽어 둔 요청(intent)에 시각만 채워 잇는다.
    읽어 둔 요청이 없으면 원래 말(said)에 오전·오후를 넣어 처음부터 다시 처리한다."""
    pos = clock.find(text, both[0].hour).start(2) if pos is None else pos
    said = f"{both[0].hour}시" + (f" {both[0].minute}분" if both[0].minute else "")
    options = [{"id": f"HALF-{n}", "label": f"{half} {said}", "passed": False, "card": None, "reason": "'오전'이나 '오후'라고 말씀해 주세요.",
                "said": f"{text[:pos]}{half} {text[pos:]}", "at": at.strftime("%H:%M"),
                "intent": intent.model_copy(update={"at": at.isoformat()}).model_dump(exclude_none=True) if intent else None}
               for n, (half, at) in enumerate(zip(("오전", "오후"), both, strict=True), 1)]
    return {"reply": f"{name}, {both[0]:%m/%d} {options[0]['label']}인가요, {options[1]['label']}인가요?",
            "card": None, "action": None, "options": options}


def settle_half(text: str, at: str, state: TripState, item: Item, now: datetime | None) -> tuple[str, dict[str, Any] | None]:
    """이미 바꿨다는 말의 시각이 오전인지 오후인지: (오전·오후를 채운 말, 물어야 하면 되묻는 답)."""
    text = clock.plain(text)
    both = halves(text, at, state, item, now)
    if len(both) > 1:
        return text, ask_half(text, item.display_name, both)
    if not both:
        return text, None
    pos = clock.find(text, both[0].hour).start(2)
    return f"{text[:pos]}{'오전' if both[0].hour < 12 else '오후'} {text[pos:]}", None


def asks_half(out: dict) -> bool:
    """오전·오후를 되묻는 답인지."""
    return bool(out.get("options")) and "said" in out["options"][0]


def half_answer(text: str, options: list[dict] | None) -> dict | None:
    """직전에 오전·오후를 물었고 이 말이 그 답이면 고른 쪽(ask_half의 후보). 다른 말이면 None."""
    if not options or "said" not in options[0]:
        return None
    end = r"\s*(?:이에요|이예요|예요|에요|이요|요|이야|야|이지|으로|로|에|걸로|거로|거)?\s*(?:해\s*줘|해\s*주세요|할게|할게요|부탁해|바꿔\s*줘|추가해\s*줘)?\s*[.!~]*"
    t = clock.plain(re.sub(r"^(?:네|응|어|아)[,\s]+", "", text.strip()))
    t = re.sub(r"^(?:오전|오후|새벽|아침|저녁|밤)\s*말고\s*", "", t)
    if m := re.fullmatch(ORDINAL + r"\s*(?:거|걸)?" + end, t):
        n = "첫두세".find(m[1]) if m[1] in "첫두세" else int(m[1]) - 1
        return options[n] if n < len(options) else None
    if m := re.fullmatch(rf"(오전|새벽|아침|오후|저녁|밤|낮|점심)(?:\s*(\d{{1,2}})\s*시\s*(반|(\d{{1,2}})\s*분)?)?{end}", t):
        pick = options[0 if m[1] in ("오전", "새벽", "아침") else 1]
        minute = 30 if m[3] == "반" else int(m[4] or 0)
        same = not m[2] or (int(m[2]) == int(options[0]["at"][:2]) and minute == int(pick["at"][3:]))
        return pick if same else None
    if m := re.fullmatch(rf"(\d{{1,2}})\s*시\s*(반|(\d{{1,2}})\s*분)?{end}", t):
        at = f"{int(m[1]):02d}:{30 if m[2] == '반' else int(m[3] or 0):02d}"
        return next((o for o in options if o["at"] == at and int(m[1]) > 12), None)
    return None


def _today(state: TripState, now: datetime | None) -> datetime:
    return (now or datetime.now(UTC)).astimezone(ZoneInfo(state.tz))


def _item_at(item_id: str | None, state: TripState) -> datetime | None:
    item = next((i for i in state.items if i.id == item_id), None)
    at = getattr(item, "at", None) or getattr(item, "pickup_at", None)
    return parse_aware(at).astimezone(ZoneInfo(state.tz)) if at else None


def _when_base(item_id: str | None, state: TripState, now: datetime | None) -> datetime:
    """'21시로'처럼 날짜 없는 시각은 그 일정의 날짜, '내일'이 붙으면 오늘(now) 기준."""
    return _item_at(item_id, state) or _today(state, now)


def _minutes_in_clock(raw: str, t: str, start: int, item_id: str | None, state: TripState, now: datetime | None) -> bool:
    """'내일 21:30 미뤄줘'의 30분이 옮길 양이 아니라 새 시각의 분인지. raw: 사용자가 쓴 그대로('21:30'은 늘 시각이다)."""
    day = next((_today(state, now).date() + timedelta(days=d) for w, d in DAYS.items() if w in t), None)
    return bool(re.search(r"\d:\d\d\s*(?:미|늦|당)", raw)) or clock.in_clock(t, start, _item_at(item_id, state), day)


SELF_DELAY = r"늦잠|지각|늦어|늦을\s*(것|거)\s*같|늦겠|늦을\s*듯|놓쳤"


def _unconfirmed_add(text: str) -> bool:
    return bool("추가" in text and (re.search(NO, text) or re.search(COND, text)
                or re.search(r"(?:생각|의사|계획).*(?:없|아니)|추가할까|추가할지|고민", text)))


def _read_intent(t: str, state: TripState) -> Intent | None:
    """명시적인 조회와 여행 밖 요청을 실행 해석 전에 분리한다."""
    travel = re.search(r"항공|비행|렌터카|렌트카|택시|리무진|시내버스|셔틀|숙소|호텔|체크인|수하물|입장권|박물관|약속|스테이|KE[0-9]|예약|일정|제안|차가 없", t)
    # 사용자가 넣은 일정은 이름이 '점심'·'카페'여도 여행 이야기다. 새로 추천해 달라는 말은 아니다
    travel = travel or (not re.search(r"추천|맛집", t) and any(
        i.status != "cancelled" and len(name := getattr(i, "name", None) or "") > 1 and name in t for i in state.items))
    request = re.search(r"추천|알려|방법|어떻게|만드는 법|써\s*줄|써\s*줘|지어\s*줘|골라\s*줘|주의할|궁금", t)
    if request and not travel and not re.search(r"추가|승인|거절|바꿔|옮겨", t):
        return Intent(kind="out_of_scope")
    if is_knowledge_question(t) or (
        re.search(r"렌터카|차량\s*인수|대한항공|국내선|숙박업|호텔|숙소|수하물|셔틀|항공", t)
        and re.search(r"규정|기준|근거|위약금|환급|노쇼|영업시간|마감|배차|연결\s*보호", t)
        and re.search(r"\?|알려|찾아|자료|보여|몇|얼마|뭐|있니", t)
        and not re.search(r"지금|내일|오늘|표시|상태|예약대로|확정까지|살아 있", t)
    ):
        return Intent(kind="ask", query=t)
    if (re.search(r"예약대로|잡혀 있|표시돼|표시되|표시가|변경됨|미해결 상태|취소됐|취소된 상태|업체 확정|아직 살아|그대로야|그대로예요|바뀌었어|바뀌었나|변경됐어|변경됐나", t)
            and not re.search(r"해\s*줘|바꿔|취소해|옮겨|미뤄|추가|승인해|거절해", t)):
        item = _item_by_words(t, state)
        if item:
            return Intent(kind="status", item_id=item)
    # '오늘 일정에 변동 있어?'처럼 전체 변화를 묻는 말: 자료 검색(ask)이 아니라 상태 답(최근 소식 포함)
    if (re.search(r"변동|바뀐\s*(?:거|것|게|일정)|달라진\s*(?:거|것|게|일정)|변경\s*사항", t) and re.search(r"있|없", t)
            and not re.search(r"해\s*줘|바꿔|취소해|옮겨|미뤄|추가|승인해|거절해", t)):
        return Intent(kind="status", item_id=_item_by_words(t, state))
    return None


_ITEM_WORDS = {"rental": r"렌터카|차", "appointment": r"약속|친구\s*만나", "hotel": r"숙소|호텔", "flight": r"항공|비행", "ticket": r"입장권|박물관"}


def _single_edit_target(text: str, state: TripState) -> str | None:
    matches = {item.id for item in state.items if item.status != "cancelled" and (
        (getattr(item, "name", None) and item.name in text)
        or (getattr(item, "flight", None) and item.flight in text)
        or (item.type in _ITEM_WORDS and re.search(_ITEM_WORDS[item.type], text)))}
    return next(iter(matches)) if len(matches) == 1 else None


def _edit_revision(text: str, state: TripState) -> tuple[Intent, str] | None:
    """같은 발화에서 앞선 시간 변경을 철회하거나 정정한 경우만 처리한다."""
    marker = re.search(r"(?<!\w)(?:아니(?:요)?(?![가-힣])|정정할게|잠깐|(?=그냥\s*그대로|취소할게))", text)
    if not marker:
        return None
    first, tail = text[:marker.start()], text[marker.end():]
    if not re.search(r"미뤄|늦춰|당겨|옮겨|바꿔", first) or not re.search(r"분|시간|\d+\s*시", first):
        return None
    tail = tail.strip(" ,，.!~")
    unclear = Intent(kind="unclear")
    if re.fullmatch(r"(?:그냥\s*)?(?:그대로\s*(?:둘게|둬|두자)|변경하지\s*마|됐어|하지\s*마)요?", tail):
        return unclear, "시간 변경 요청을 철회했어요. 일정은 변경하지 않았어요."
    if "취소" in tail:
        return unclear, "시간 변경 요청을 철회할까요, 약속 자체를 취소하려는 건가요? 일정은 변경하지 않았어요."
    ask = "어떤 일정을 얼마나 옮길지 다시 알려 주세요. 일정은 변경하지 않았어요."
    target = _single_edit_target(first, state)
    if not target or re.search(r"그리고|또는|아니면|말고|지\s*마|[?？]", first):
        return unclear, ask
    change = re.fullmatch(r"(?:(.+?)\s+)?(\d{1,4})\s*분(?:만)?\s*(미뤄|늦춰|당겨)\s*(?:줘|주세요)?", tail)
    if not change or (change[1] and (_single_edit_target(change[1], state) != target
                                    or re.search(r"\d|아니|또는|그리고", change[1]))):
        return unclear, ask
    minutes = int(change[2])
    if not 1 <= minutes <= 1440:
        return unclear, ask
    return Intent(kind="edit", item_id=target, minutes=-minutes if change[3] == "당겨" else minutes), ""


def by_rules(text: str, state: TripState, now: datetime | None = None) -> Intent:
    """명시적 단일 명령과 녹화 없는 문장을 정해진 표현으로 해석한다."""
    t = text.strip()
    if revision := _edit_revision(text, state):
        return revision[0]
    if read := _read_intent(t, state):
        return read
    t = clock.plain(t)
    if _unconfirmed_add(t):
        return Intent(kind="unclear")
    if _is_booking_card(t, state):
        return Intent(kind="booking_card")
    if re.search(r"날씨|맛집|식당|관광지|환율", t):
        return Intent(kind="out_of_scope")
    if re.search(r"어떻게 됐|어때|상태|됐어\?|됐나", t):
        return Intent(kind="status", item_id=_item_by_words(t, state))
    if re.search(STOP, t):  # '당기지 마', '추가하지 마', '거절하지 마': 바꾸는 명령을 하지 말라는 말(진 #179 리뷰)
        return Intent(kind="unclear")
    # 명시적 거절 말이 먼저. '비싸'만 있으면 '왜 더 비싸?' 같은 값 질문인지 본다(상재 #155 리뷰)
    if re.search(r"싫|거절|별로|안\s*할", t) or (re.search(r"비싸", t) and not re.search(PRICE_QUESTION, t)):
        reason = ("cost_over" if re.search(r"비싸|비용|돈|예산|가격", t) else "transfer_inconvenient" if re.search(r"환승|갈아", t)
                  else "time_mismatch" if re.search(r"늦|시간", t) else "custom")
        return Intent(kind="reject", reason=reason, item_id=_flight_said(t, state))
    if explicit := _setting_request(t):
        return explicit
    if "추가" in t and not re.search(r"추가\s*(비용|예산|요금)", t):
        # "점심 1시 카페"의 점심은 시각의 말이고, "점심 1시"뿐이면 일정 이름이다
        named = re.sub(rf"(?:아침|점심)\s*(?={CLOCK}[에부터쯤경까지]*\s+(?!추가|일정|약속)[가-힣A-Za-z])", "", t)
        title = re.sub(rf"(?:오전|오후|저녁|밤|새벽|아침|점심|낮)에(?=\s)|{CLOCK}(?:\s*까지|(?:에|부터|쯤|쯤에|경|경에)(?=\s))?|오늘|내일|모레|추가.*$|약속|일정|[~\-]\s*(?={CLOCK})", " ", named).split()
        return Intent(kind="add", title=" ".join(title) or None, at=_clock_at(t, _today(state, now)))
    if re.search(r"늦춰|당겨|미뤄|바꿔|옮겨", t) and (re.search(r"\d+\s*(분|시간)|[한두세네]\s*시간", t) or re.search(CLOCK, t)):
        item = _item_by_words(t, state)
        # '1시간 30분 늦춰'는 시간과 분을 합친다
        m = re.search(r"(?:(\d+|한|두|세|네)\s*시간)?\s*(?:(\d+)\s*분)?\s*(늦춰|미뤄|당겨)", t)
        moved = bool(m and m[2] and not m[1] and _minutes_in_clock(text, t, m.start(2), item, state, now))
        if m and (m[1] or m[2]) and not moved:
            minutes = (delay_minutes(m[0]) or 0) * (-1 if m[3] == "당겨" else 1)
            return Intent(kind="edit", item_id=item, minutes=minutes)
        base = _today(state, now) if any(w in t for w in DAYS) else _when_base(item, state, now)
        new = clock.target(t)
        return Intent(kind="edit", item_id=item, at=_clock_at(t, base, new) if new else None)
    # '늦잠 자서 1시간 늦어': 일정 수정(늦춰줘)·상태 질문 뒤에 본다. 주어가 일정이면('비행기 놓쳤어', '반납 늦어도 돼?') 신고가 아니다(희주 #178 리뷰)
    if re.search(SELF_DELAY, t) and not re.search(rf"({FLIGHT}|항공|렌터카|반납).*({SELF_DELAY})", t):
        return Intent(kind="self_delay", minutes=delay_minutes(t))
    fix = t.split("말고")[-1]  # '3만 원 말고 5만 원으로'는 고친 값(뒤)을 읽는다(진 #179 리뷰)
    if re.search(r"예산\D*?-?\d+\s*(만)?\s*원", t) and (m := re.search(r"(-?\d+)\s*(만)?\s*원", fix)):
        return Intent(kind="option", name="max_extra_cost", value=int(m[1]) * (10000 if m[2] else 1))
    if re.search(r"환승\D*?\d+\s*(번|회)", t) and (m := re.search(r"(\d+)\s*(번|회)", fix)):
        return Intent(kind="option", name="max_transfers", value=int(m[1]))
    if re.search(r"수하물|짐", t) and re.search(r"있|없", t) and not re.search(r"얼마나|몇 분|걸려|걸리", t):
        return Intent(kind="answer", field="traveler.checked_bag", value="없" not in t)
    if re.search(r"\?$|나요|까$|되나|돼$|어떡|어떻게 (돼|해|하)|뭐야|얼마|언제|몇", t) and find_sources(t, state):
        return Intent(kind="ask", query=text.strip())
    if re.search(r"승인|그걸로|바꿔|할게", t) or (_last_alternative(t, state) and re.search(r"해\s*줘|해 주세요|좋아|갈게|선택할래|선택해", t)):
        alt = _last_alternative(t, state)
        # 부정·조건이 섞이거나 '말고' 뒤에 고른 게 없으면 승인으로 넘기지 않고 되묻는다: 틀려도 실행 쪽으로 틀리지 않게
        if _unsafe_approval(t) or re.search(UNSURE, t) or ("말고" in t and alt is None):
            return Intent(kind="unclear")
        return Intent(kind="approve", alternative_id=alt, item_id=_flight_said(t, state))
    return Intent(kind="unclear")


def _is_booking_card(text: str, state: TripState) -> bool:
    """'택시로 바꿔줘'처럼 지상 대안 이름이 나오면 승인이지 항공편 카드가 아니다."""
    return (bool(re.search(BOOKING_CARD, text)) and not re.search(NOT_BOOKING_CARD, text)
            and _last_alternative(text, state) is None)


def _outdoor_named(text: str, state: TripState) -> list[str]:
    """예보 카드에 표시한 야외 일정의 전체 이름을 그대로 말한 경우만 찾는다."""
    target = text.split("말고")[-1]
    named = [i for i in state.items if i.status != "cancelled" and getattr(i, "name", None) and i.name in target]
    return [i.id for i in named] if any(getattr(i, "outdoor", False) is True or getattr(i, "weather_area", None)
                                        for i in named) else []


def _item_by_words(text: str, state: TripState) -> str | None:
    if named := _outdoor_named(text, state):
        return named[0] if len(named) == 1 else None
    named = [i for i in state.items if getattr(i, "name", None) and i.name in text
             or getattr(i, "flight", None) and i.flight in text]
    if len(named) == 1:
        return named[0].id
    for kind, pattern in _ITEM_WORDS.items():
        if re.search(pattern, text):
            matches = [i.id for i in state.items if i.type == kind and i.status != "cancelled"]
            return matches[0] if len(matches) == 1 else None
    return None


def _flight_said(text: str, state: TripState) -> str | None:
    """'대체편 승인해줘'처럼 항공편을 말했으면 항공편 일정 id. 승인·거절을 항공편 제안으로 좁힐 때 쓴다."""
    # '대체편 말고 택시로'는 택시를 말한 것: '말고' 뒤만 본다. '다른 편'도 항공편(편의점은 EDGE가 뺀다)
    if re.search(rf"(대체|다른|딴)\s*(항공)?{EDGE}|{FLIGHT}", text.split("말고")[-1]):
        return next((i.id for i in state.items if i.type == "flight"), None)
    return None


def _last_alternative(text: str, state: TripState) -> str | None:
    """'택시 말고 리무진으로'처럼 둘 다 나오면 뒤에 나온 것을 고른 것으로 본다. '말고' 앞의 대안은 고른 게 아니다."""
    cut = text.rfind("말고")
    # 같은 위치에서 끝나는 '콜택시'와 '택시'는 더 긴 이름을 우선한다.
    found = []
    for option in state.alternatives:
        name = option["name"].split()[0]
        if option["id"] == "ALT-CALLTAXI":
            name = "콜택시"
        pos = text.rfind(name)
        if pos > cut:
            found.append((pos + len(name), len(name), option["id"]))
    return max(found)[2] if found else None


def _context(state: TripState) -> str:
    """AI에 주는 최소 정보. 대화 전체·평가 답(expected)은 넣지 않는다."""
    return json.dumps({
        "items": [{"id": i.id, "type": i.type, "name": getattr(i, "name", None)} for i in state.items],
        "alternatives": [{"id": a["id"], "name": a["name"]} for a in state.alternatives],
        "pending_proposals": [p.model_dump() for p in state.proposals if p.status == "pending_approval"],
        "asked_questions": [n["question"] for n in state.notified if n.get("question")],
        "options": list(policy.OPTION_NAMES),
    }, ensure_ascii=False)


PROMPT = ("너는 여행 비서의 말 해석기다. 사용자 말을 Intent 하나로만 바꾼다. 계산·답변·실행은 하지 않는다.\n"
          "status=일정 상태 질문, approve=제안 승인 또는 대안 선택, reject=제안 거절, answer=물어본 질문(asked_questions)의 답, "
          "option=설정 변경(name=options 중 하나, value=새 값, 금액은 원 단위 정수. field는 쓰지 않는다), edit=일정 수정·추가, out_of_scope=여행 일정과 무관, "
          "add=일정 추가(title·at), self_delay=사용자 본인이 늦는다는 신고(늦잠·지각, minutes=늦는 분, 모르면 비움. '약속 늦춰줘' 같은 일정 수정은 edit), booking_card=다른·대체 항공편을 보거나 비행기를 바꾸거나 다시 예약하려는 말(예: '저녁 비행기로 갈 수 있어?', '비행기 못 타면 뭐 타고 가?', '이거 말고 다른 시간 거'), ask=규정·예약 원문을 찾아봐야 하는 질문(query=검색어 핵심 낱말 2~4개, 예 '렌터카 마감 인수'), unclear=애매함. edit는 item_id와 minutes(늦추면 +, 당기면 -) 또는 at(ISO, 여행 시간대). "
          "id는 주어진 목록에 있는 것만 쓴다.")


# 작은 로컬 모델(Gemma 4B)용 덧붙임. 판단 순서·헷갈리는 예시가 없으면 승인을 설정 변경으로 읽었다(12/16 채점 8/21 → 20/21)
LOCAL_PROMPT = PROMPT + """
판단 순서(위에서 먼저 맞는 것):
1. 대안 이름(alternatives의 name)을 고르거나 타겠다는 말 → approve, alternative_id=그 대안 id. '말고'·'싫고' 앞에 나온 대안은 고른 것이 아니다.
2. 지금 제안을 하지 않겠다·싫다·비싸다 → reject.
3. 다른 항공편·비행기를 보려는 말 → booking_card.
4. 일정이 지금 어떤지 묻는 말 → status, item_id=그 일정 id.
5. 일정 시각을 늦추거나 당기는 말 → edit. 새 일정을 넣는 말 → add.
6. option은 '앞으로의 기준'(예산 한도, 환승 횟수, 알림 방식)을 바꾸는 말일 때만. 이번에 무엇을 탈지는 option이 아니다.
7. 여행 일정과 무관(맛집 추천, 날씨 잡담) → out_of_scope. 규정·원문을 찾아야 하는 질문 → ask.
해당 kind에 필요한 칸만 채우고 나머지 칸은 모두 null로 둔다.
예시:
'리무진으로 갈게' → {"kind":"approve","alternative_id":"(리무진 id)"}
'그 제안 안 할래' → {"kind":"reject"}
'호텔 체크인 괜찮아?' → {"kind":"status","item_id":"(숙소 id)"}
'알림은 문자로 받을래' → {"kind":"option","name":"notify_by","value":"sms"}
'약속 30분 당겨줘' → {"kind":"edit","item_id":"(약속 id)","minutes":-30}
'영화 추천해줘' → {"kind":"out_of_scope"}
'리무진 말고 시내버스로 해줘' → {"kind":"approve","alternative_id":"(시내버스 id)"}  ('말고' 뒤가 고른 것)
'리무진 말고 해줘' → {"kind":"unclear"}  (무엇을 고를지 없음)
'괜찮으면 진행해줘' → {"kind":"unclear"}  (조건이 붙은 승인은 되묻는다)
'대체편은 왜 늦게 도착해?' → {"kind":"ask"}  (이유를 묻는 말은 카드가 아니다)
'대체편 마음에 안 들어' → {"kind":"reject"}"""
# 해석 종류마다 코드가 읽는 칸. 작은 모델은 상관없는 칸도 채우므로 나머지는 버린다
KEEP = {"status": {"item_id"}, "approve": {"alternative_id"}, "reject": {"reason"}, "answer": {"field", "value"},
        "option": {"name", "value"}, "edit": {"item_id", "minutes", "at"}, "add": {"title", "at"}, "ask": {"query"}}


def _local_schema(state: TripState) -> type[BaseModel]:
    """id·옵션 이름을 지금 여행에 있는 값으로만 고르게 한 응답 형식(작은 모델이 없는 id를 지어내지 못하게)."""
    def one_of(values):
        return (Literal[tuple(values)] | None, None) if values else (None, None)
    fields = {k: (f.annotation, f.default) for k, f in Intent.model_fields.items()}
    fields["kind"] = (Intent.model_fields["kind"].annotation, ...)
    fields |= {"item_id": one_of(i.id for i in state.items), "alternative_id": one_of(a["id"] for a in state.alternatives),
               "name": one_of(policy.OPTION_NAMES)}
    return create_model("Intent", **fields)


def _complete(intent: Intent, state: TripState) -> bool:
    """코드가 실행할 수 있을 만큼 칸이 찼는지. 아니면 상위 모델에 넘긴다."""
    match intent.kind:
        case "unclear":
            return False
        case "approve":
            return bool(intent.alternative_id or any(p.status == "pending_approval" for p in state.proposals))
        case "option":
            return intent.name is not None and intent.value is not None
        case "edit":
            return bool(intent.item_id and (bool(intent.minutes) != bool(intent.at)))
        case "add":
            return bool(intent.title and intent.at)
    return True


def by_local(text: str, state: TripState, now: datetime | None = None) -> Intent | None:
    """로컬 모델 해석. 꺼짐·시간 초과·형식 실패·칸 부족이면 None(상위 모델로)."""
    model = agent.local_model()
    if model is None:
        return None
    try:
        raw = model.with_structured_output(_local_schema(state), method="json_schema").invoke(
            [SystemMessage(LOCAL_PROMPT), HumanMessage(_ask_text(text, state, now))])
    except Exception:  # noqa: BLE001 — 로컬 모델은 선택 사항: 어떤 실패든 상위 모델이 대신한다
        return None
    if not isinstance(raw, BaseModel) or not hasattr(raw, "kind"):
        return None
    data = {k: v for k, v in raw.model_dump(exclude_none=True).items() if k == "kind" or k in KEEP.get(raw.kind, ())}
    if isinstance(v := data.get("value"), str) and v.lower() in ("true", "false"):
        data["value"] = v.lower() == "true"
    elif isinstance(v, str) and v.lstrip("-").isdigit():  # '50000'처럼 글자로 준 숫자
        data["value"] = int(v)
    if raw.kind in ("approve", "reject"):  # 항공편 제안인지는 코드가 말에서 정한다(모델의 item_id는 안 믿음)
        data["item_id"] = _flight_said(text, state)
    if raw.kind == "ask":
        data.setdefault("query", text)
    intent = Intent(**data)
    return intent if _complete(intent, state) else None


def _ask_text(text: str, state: TripState, now: datetime | None) -> str:
    return f"여행 정보: {_context(state)}\n지금(여행 시간대): {_today(state, now).isoformat()}\n사용자: {text}"


COND = r"(으|다|되|하)면"
NO = rf"말고|싫|(?<![가-힣])안\s*[가-힣]|(?<![가-힣])못|{STOP}"  # '제안'·'안내'의 안은 부정이 아니다


def _unsafe_approval(text: str) -> bool:
    return bool(re.search(r"설정|모르겠|고민|할까|(?:뭘|뭐로|무엇으로|어느|어떤|어떻게).*할까|(?:싸|저렴하|가능하|괜찮으|빠르)면", text))


def _setting_request(text: str) -> Intent | None:
    amount = re.fullmatch(r"추가\s*(?:비용|예산)(?:은|을)?\s*(?:최대\s*)?(\d+)?\s*(만)?\s*원(?:으로)?\s*"
                          r"(?:설정해|낮춰|바꿔|올려)\s*줘[.!]?", text)
    if amount and (amount[1] or amount[2]):
        value = int(amount[1] or 1) * (10000 if amount[2] else 1)
        return Intent(kind="option", name="max_extra_cost", value=value)
    transfers = re.fullmatch(r"(?:딱\s*)?(한|두|세|\d+)\s*번까지(?:만)?\s*갈아타도록\s*설정해\s*줘[.!]?", text)
    if transfers:
        count = {"한": 1, "두": 2, "세": 3}.get(transfers[1], transfers[1])
        return Intent(kind="option", name="max_transfers", value=int(count))
    return None


def _guard(intent: Intent, text: str, state: TripState, now: datetime | None = None) -> Intent:
    """모델 답을 코드가 한 번 더 본다: 틀려도 실행 쪽으로 틀리지 않게, 숫자는 코드가 읽은 값으로(12/16 실측 오류들)."""
    if revision := _edit_revision(text, state):
        return revision[0]
    if intent.kind == "answer" and re.search(r"얼마나|몇 분|걸려|걸리", text):
        return by_rules(text, state, now)
    if intent.kind in ("edit", "unclear") and (ruled := by_rules(text, state, now)).kind == "self_delay":
        return ruled  # '늦잠 자서 1시간 늦어'는 내가 늦는 신고(#178): 모델이 일정 늦추기로 읽어도 코드 계산으로
    neg = [m.end() for m in re.finditer(NO, text)]
    alt = _last_alternative(text[neg[-1]:], state) if neg else None  # 부정어 뒤에 나온 대안만 고른 것
    if intent.kind == "booking_card" and alt and "말고" in text:  # '다른 비행기 말고 택시로'는 택시 승인
        intent = Intent(kind="approve")
    if intent.kind == "approve":
        if _unsafe_approval(text) or re.search(COND, text) or (neg and not alt):
            return Intent(kind="unclear")  # 조건·부정이 붙었는데 그 뒤에 고른 대안이 없다
        return intent.model_copy(update={"alternative_id": alt or intent.alternative_id})
    if intent.kind in ("reject", "edit", "add", "option") and re.search(STOP, text):
        return Intent(kind="unclear")  # 금지 명령은 무엇을 바꾸든 카드를 만들지 않는다(진 #179 리뷰)
    if intent.kind in ("reject", "edit", "add", "option") and re.search(COND, text):
        return Intent(kind="unclear")  # '비싸지 않으면', '시간 되면'
    if intent.kind == "add" and (_unconfirmed_add(text) or re.search(NO, text)):
        return Intent(kind="unclear")
    if intent.kind in ("edit", "option"):
        ruled = by_rules(text, state, now)
        if ruled.kind == intent.kind:
            # 절대 시각과 상대 이동량을 섞거나 모델이 다른 일정을 선택하지 않게 한다.
            return ruled
        if intent.kind == "edit":
            if named := _outdoor_named(text, state):
                return intent.model_copy(update={"item_id": named[0] if len(named) == 1 else None})
            if item := _item_by_words(text, state):
                return intent.model_copy(update={"item_id": item})
    return intent


def _direct_intent(text: str, state: TripState, now: datetime | None) -> Intent | None:
    """전체 문장이 명확한 단일 요청일 때만 모델 해석을 생략한다."""
    if revision := _edit_revision(text, state):
        return revision[0]
    if setting := _setting_request(text.strip()):
        return setting
    t = text.strip().rstrip(".!")
    if read := _read_intent(t, state):
        return read
    t = clock.plain(t)
    if _unconfirmed_add(t):
        return Intent(kind="unclear")
    if (bag := checked_bag(t)) is not None:
        return Intent(kind="answer", field="traveler.checked_bag", value=bag)
    if re.search(r"뭘로|뭐로|어느|어떤", t) and re.search(r"할까|고를까|나을까", t):
        return Intent(kind="unclear")
    if not re.search(STOP, t) and not re.search(COND, t):
        if re.fullmatch(r"(?:택시|버스|리무진)(?:를|을)?\s*타면\s*멀미(?:가\s*나서|해서)\s*싫어(?:요)?", t):
            pending = [p.alternative_id for p in state.proposals if p.status == "pending_approval"]
            if len(pending) != 1 or not pending[0] or _last_alternative(t, state) != pending[0]:
                return Intent(kind="unclear")
            return Intent(kind="reject", reason="custom")
        add = re.fullmatch(rf"(?:오늘|내일|모레)?\s*{CLOCK}\s*(?P<title>[가-힣A-Za-z0-9 ]+?)"
                           r"(?:을|를)\s*일정에\s*넣어\s*(?:줘|주세요)", t)
        if not add:
            add = re.fullmatch(rf"(?:오늘|내일|모레)?\s*{CLOCK}\s*까지\s*(?P<title>[가-힣A-Za-z0-9 ]+?)"
                               r"\s*(?:약속|일정)\s*추가해\s*(?:줘|주세요)", t)
        if add and (at := _clock_at(t, _today(state, now))):
            title = add["title"].strip()
            if title and not re.search(r"말고|그리고|대신|취소|삭제|거절|승인|추가|\d+\s*시", title):
                return Intent(kind="add", title=title, at=at)
        if re.search(SELF_DELAY, t) and not re.search(r"[?]|말고|지만|그리고|해\s*줘|바꿔|옮겨|미뤄|당겨", t):
            ruled = by_rules(t, state, now)
            if ruled.kind == "self_delay" and ruled.minutes:
                return ruled
        if re.fullmatch(r"(?:이\s*)?제안(?:은|을)?\s*거절해\s*줘", t):
            return by_rules(t, state, now)
        if re.fullmatch(r".+예약\s*상태\s*확인\s*(?:부탁해|해\s*줘|해\s*주세요)", t):
            return by_rules(t, state, now)
    if re.fullmatch(r"(?:위탁\s*)?수하물(?:이)?\s*(?:있어|없어)요?\?", t):
        return Intent(kind="unclear")
    if re.fullmatch(r"(?:(?:대체편|다른\s*편|비행기\s*변경|제안)\s*)?(?:승인해줘|거절할게|거절할래|거절해줘|안\s*할게)", t):
        return by_rules(text, state, now)
    if re.fullmatch(r"(?:택시|리무진|시내버스)(?:로|으로)\s*해줘", t):
        ruled = by_rules(text, state, now)
        if ruled.alternative_id:
            return ruled
    if re.fullmatch(r"(?:(?:택시비\s*)?예산\s*[0-9]+\s*만?\s*원|환승\s*[0-9]+\s*(?:번|회))(?:으로|로|까지)?", t):
        ruled = by_rules(text, state, now)
        if ruled.kind == "option":
            return ruled
    if t == "렌터카는 어떻게 됐어?" or re.fullmatch(r"(?:위탁\s*)?수하물(?:이)?\s*(?:있어|없어)요?", t):
        return by_rules(text, state, now)
    return None


def interpret(text: str, state: TripState, mode: str | None, now: datetime | None = None,
              reserve: Callable[[], bool] | None = None) -> tuple[Intent, str, int]:
    """(해석, 'local'|'ai'|'rules', 유료 AI 호출 수). mode가 None이면 AI를 부르지 않는다(하루 상한 도달 등).

    명확한 단일 요청을 먼저 처리하고 로컬 모델(LOCAL_MODEL)이 켜져 있으면 사용한다. 해석하지 못하면 상위 모델에 넘긴다. 꺼져 있으면 예전처럼 작은 모델.
    reserve: 유료 모델을 부르기 직전에 한도 1회를 잡는다. False면 규칙으로(호출 0회).
    """
    if direct := _direct_intent(text, state, now):
        return direct, "rules", 0
    if mode is None or _is_booking_card(text, state):
        return by_rules(text, state, now), "rules", 0
    if intent := by_local(text, state, now):
        return _guard(intent, text, state, now), "local", 0
    if mode != "cached" and reserve and not reserve():
        return by_rules(text, state, now), "rules", 0
    # 서버 잠금 안에서 부르므로 오래 기다리지 않는다: 넘으면 아래에서 규칙으로
    limits = {"timeout": CHAT_TIMEOUT, "max_retries": 0} if mode != "cached" else {}
    model = agent.make_model(mode, ambiguous=agent.local_model() is not None, **limits).with_structured_output(Intent)
    try:
        intent = model.invoke([SystemMessage(PROMPT), HumanMessage(_ask_text(text, state, now))])
    except CacheMiss:  # 녹화 없는 문장: 유료 호출 없이 규칙으로
        return by_rules(text, state, now), "rules", 0
    except Exception:  # noqa: BLE001 — 형식 오류나 제공자 오류(네트워크·429·5xx): 1회로 세고 규칙으로
        intent = None
    if not isinstance(intent, Intent):
        return by_rules(text, state, now), "rules", 1
    return _guard(intent, text, state, now), "ai", 1


# --- 답과 확인 카드 (코드) ---

def _hm(at: str, state: TripState, fmt: str = "%H:%M") -> str:
    return parse_aware(at).astimezone(ZoneInfo(state.tz)).strftime(fmt)


def _alt_name(state: TripState, alt_id: str | None) -> str:
    return next((a["name"] for a in state.alternatives if a["id"] == alt_id), alt_id or "?")


def _arrival_text(news, state):
    fmt = "%H:%M" if _hm(news["before"], state, "%m/%d") == _hm(news["after"], state, "%m/%d") else "%m/%d %H:%M"
    before, after = (_hm(news[k], state, fmt) for k in ("before", "after"))
    if news["before"] == news["after"]:
        return f"{news['flight']} 도착이 예약 시각 {after}(으)로 돌아왔어요."
    return f"{news['flight']} 도착이 {before}에서 {after}(으)로 바뀌었어요."


def _no_ride_yet(state: TripState, news: dict | None) -> bool:
    """공항에서 나오는 시간을 몰라 이동 대안을 낼 수 없는 소식인지. 이때는 제안 카드가 없어 챗봇이 소식을 직접 말해야 한다."""
    return bool(news) and any(
        i.type == "flight" and (i.id == news["flight_id"] if "flight_id" in news else getattr(i, "flight", None) == news["flight"])
        and calc.baggage_unknown(state, i) for i in state.items)


def status_text(state: TripState, item_id: str | None, news: dict | None = None) -> str:
    """news: 최근 도착 시각 변경 요약({flight, before, after, at_risk}). 예약 상태는 지연이 와도 그대로라 함께 알린다."""
    base = _item_status(state, item_id)
    if not news:
        return base
    connection = None
    if flights := news.get("flights"):
        # 다른 편의 정시 복귀로 문의한 일정의 경고를 덮지 않는다.
        targeted = next((n for n in flights if item_id and item_id == n.get("flight_id")), None)
        # 연결편 자체가 정시여도 앞 비행기가 출발 시각을 넘길 수 있다.
        incoming = next((n for n in flights if item_id and item_id in n.get("warnings", {})), None)
        if targeted and incoming and not targeted.get("cancelled") and not targeted.get("unclear"):
            connection, targeted = targeted, incoming
        if item_id and not targeted:
            targeted = next((n for n in flights if item_id in n.get("warnings", {}) or item_id in n.get("at_risk", [])), None)
        if item_id and not targeted:
            targeted = next((n for n in flights if gmail_priority.related(state, n, item_id)), None)
        news = targeted or next((n for n in flights if n.get("cancelled") or n.get("unclear")
                                 or n.get("warnings") or n.get("at_risk")), news)
    item = next((i for i in state.items if i.id == item_id), None) or next((i for i in state.items if i.type == "rental"), None)
    if item and item.type == "flight" and item.id in news.get("warnings", {}) and item.status != "cancelled":
        base = f"{item.display_name} 탑승 가능 여부와 변경 방법을 항공사에 확인해 주세요."
        if connection:
            base = f"{_arrival_text(connection, state)} {base}"
    if news.get("cancelled"):
        head = f"{news['flight']}편 결항 소식을 받았어요. 대체 항공편과 이후 일정을 확인해 주세요."
        # 결항된 항공편을 물었으면 예약 상태('예약대로')를 덧붙이지 않는다
        return head if item is not None and getattr(item, "flight", None) == news["flight"] else f"{head}\n{base}"
    if news.get("unclear"):
        return f"{news['flight']} 변경 안내를 받았지만 바뀐 시각을 확인하지 못했어요. 일정 영향은 아직 확인 중이에요.\n{base}"
    head = _arrival_text(news, state)
    live = {i.id: i for i in state.items if i.status in ("booked", "at_risk")
            and (not getattr(i, "chat_edited", False) or news.get("revisions", {}).get(i.id) == i.revision)}
    if item is not None and (item.id == news["flight_id"] if news.get("flight_id")
                             else getattr(item, "flight", None) == news["flight"]):
        base = f"{news['flight']} 예약은 취소되지 않았어요."  # '바뀌었어요' 뒤에 '예약대로'가 붙으면 서로 어긋나 보인다
    if news.get("unknown") and item and item.status == "booked" and item.type in ("appointment", "ticket", "hotel"):
        if item.id in news.get("warnings", {}):
            base = f"{item.display_name} 예약은 그대로예요. 변경이 필요하면 업체에 확인해 주세요."
        elif gmail_priority.related(state, news, item.id):
            base = f"{item.display_name} 예약은 그대로예요. 제시간에 도착할 수 있을지는 확인이 필요해요."
    maybe = ", ".join(live[i].display_name for i in news.get("maybe", ()) if i in live and i not in news.get("warnings", {}))
    guess = f" 앞 일정에 {schedule.DEFAULT_MIN}분 머문다고 보면 {maybe}도 늦을 수 있어요." if maybe else ""
    if warnings := news.get("warnings"):
        affected = [f"{i.display_name}({warnings[i.id]})" for i in state.items if i.id in warnings]
        # 메일 경고는 새 도착 무렵까지만 본다. 그 뒤 일정도 계산에서 늦으면 함께 말한다
        affected += [live[i].display_name for i in news["at_risk"]
                     if i in live and i not in warnings and not gmail_priority.related(state, news, i)]
        if _no_ride_yet(state, news) and any(i in live for i in news["at_risk"]):
            guess += " 늦는 일정은 업체나 약속 상대에게 먼저 연락해 주세요."
        if item and item.type == "rental" and (detail := rental_status(state, item, news)):
            base = detail.text
        missing = " 나머지 일정은 영향을 아직 확인하지 못했어요." if news.get("unknown") else ""
        return f"{head} 확인할 일정은 {', '.join(affected)}이에요.{guess}{missing}\n{base}"
    risk = [live[i] for i in news["at_risk"] if i in live]
    pickup = rental_status(state, item, news) if item and item.type == "rental" and item.id in live else None
    if pickup:
        base = pickup.text
    if not news["at_risk"]:
        if news.get("unknown"):
            return f"{head} 일부 일정은 영향을 아직 확인하지 못했어요.\n{base}"
        if pickup:
            scope = "렌터카를 포함해" if pickup.on_time else "렌터카 외에"
            return f"{head} {scope} 놓치거나 취소되는 일정은 없어요.\n{base}"
        return f"{head} 다시 계산해 보니 놓치거나 취소되는 일정은 없어요.\n{base}"
    if not risk:  # 위험했던 일정은 이미 바꾸거나 취소했다
        return f"{head}\n{base}"
    pending = any(p.status == "pending_approval" for p in state.proposals)
    if not pickup and item in risk and (item.type != "rental" or not pending) and getattr(item, "vendor_status", "not_requested") == "not_requested":
        base = f"{item.display_name}: 예약은 그대로지만 바뀐 도착 시각으로는 지키기 어려워요."
    tail = "" if pending else " 늦는 일정은 업체나 약속 상대에게 먼저 연락해 주세요." if _no_ride_yet(state, news) else " 추천할 이동편은 아직 정하지 못했어요. 이동 대안을 물어봐 주세요."
    tail = guess + tail
    rest = " 나머지 일정은 아직 확인하지 못했어요." if news.get("unknown") else ""
    return f"{head} 영향 있는 일정: {', '.join(i.display_name for i in risk)}.{rest}{tail}\n{base}"


def _item_status(state: TripState, item_id: str | None) -> str:
    item = next((i for i in state.items if i.id == item_id), None) or next((i for i in state.items if i.type == "rental"), None)
    if item is None:
        return "어떤 일정을 물어보신 건지 모르겠어요. 일정 이름으로 다시 말씀해 주세요."
    name = item.display_name
    if item.type != "rental":
        return f"{name}: {STATUS_KO.get(item.status, item.status)}" + (f" ({item.home_card})" if getattr(item, "home_card", None) else "")
    if getattr(item, "demo_request_id", None):
        name = f"시연 기록 · {name}"
    match getattr(item, "vendor_status", None):
        case "waiting":
            return f"{name}: 업체 확인 대기 중이에요. 픽업 변경을 요청했고 회신 마감은 {_hm(item.reply_deadline, state)}이에요."
        case "confirmed":
            if getattr(item, "home_card", None) == "픽업 재확인 필요":
                return f"{name}: 업체가 확정한 {_hm(item.pickup_at, state, '%m/%d %H:%M')} 픽업에 늦을 수 있어 재확인이 필요해요."
            text = f"{name}: 업체가 확인했어요. {_hm(item.pickup_at, state, '%m/%d %H:%M')} 픽업이에요."
            if getattr(item, "home_card", None) == calc.PICKUP_TRAVEL_UNKNOWN:
                return text + " 다음 필수 일정까지 걸리는 이동 시간은 확인이 필요해요."
            return text
        case "timeout":
            return f"{name}: 회신 마감까지 업체 확인을 못 받았어요(미확인). 다른 이동 수단을 함께 안내해 드려요."
        case "declined":
            return f"{name}: 업체가 변경을 거절했어요. 다른 이동 수단을 안내해 드려요."
    pending = next((p for p in state.proposals if p.status == "pending_approval"), None)
    if pending:
        return (f"{name}: 제안 단계예요. {_alt_name(state, pending.alternative_id)} 이동 제안({pending.proposal_id})이 "
                f"승인을 기다리고 있고, 렌터카 예약은 아직 그대로예요.")
    return f"{name}: {STATUS_KO.get(item.status, item.status)}, {_hm(item.pickup_at, state)} 픽업이에요."


NOT_FOUND = "여행 자료에서 답을 찾지 못했어요. 예약 이름이나 일정 날짜를 넣어 다시 물어봐 주세요."


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n", text) if s.strip()]


def _hits(sentence: str, tokens: list[str]) -> int:
    """'렌터카를'과 '렌터카'처럼 조사가 붙어도 맞게, 낱말이 서로 포함되면 맞은 것으로 본다(knowledge.search와 같은 방식)."""
    words = re.findall(r"\w{2,}", sentence)
    return sum(any(t in w or w in t for w in words) for t in tokens)


SCHEDULE_LINE = r"\d{1,2}:\d{2}|영업|마감|픽업|체크인|체크아웃|운영|출발|도착"
PRIVATE_LINE = r"(?i)예약자|성명|이름|연락|탑승객|투숙객|고객명|name|guest"
_MASKS = [  # 순서 중요: 카드번호 → 전화번호 → 남은 긴 숫자
    (r"\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}", "(카드번호 가림)"),
    (r"(\+82[ .-]?)?\d{2,4}[ .-]\d{3,4}[ .-]\d{4}", "(전화번호 가림)"),  # 010 1234 5678, 064.000.0000, +82 10-...
    (r"[\w.+-]+@[\w-]+\.[\w.]+", "(메일 주소 가림)"),
    (r"\d{8,}", "(숫자 가림)"),
    (r"(?<![가-힣A-Za-z])(?!고객|회원|손님)[가-힣A-Za-z]{2,}(?=\s*(고객|회원)?님)", "(이름 가림)"),  # '홍길동님', '홍길동 고객님'
]


def mask(text: str) -> str:
    """예약 메일의 개인 정보를 가린다(희주 확인 조건). shortcut: 정해진 모양만, #141의 공용 가리기 규칙이 main에 오면 그걸로."""
    lines = ["(개인 정보 줄 가림)" if re.search(PRIVATE_LINE, line) else line for line in text.splitlines()]
    out = "\n".join(lines)
    for pattern, shown in _MASKS:
        out = re.sub(pattern, shown, out)
    return out


def booking_sources(cards: list[dict], mails: list, trip_id: str, state_trip: str) -> dict[str, dict[str, str]]:
    """'확실'로 분류됐고 서명(DKIM·DMARC)이 확인된 이 여행의 예약 메일만, 가린 글로. {record_id: {body, title}}"""
    if trip_id != state_trip:
        return {}
    sure = {c["id"]: c["title"] for c in cards if c["status"] == "sure"}
    return {m.record_id: {"body": mask(f"{m.subject}\n{m.text}"), "title": sure[m.record_id]}
            for m in mails if m.record_id in sure and m.signed}


def find_sources(query: str, state: TripState, top_k: int = 2,
                 bookings: dict[str, dict[str, str]] | None = None) -> list[dict[str, str]]:
    """실패 사례 지식 + 이 여행에 들어온 원문 메일 + 예약 메일(일정 정보 줄만)에서 근거 문장을 찾는다. 인용 검사(#19)를 통과한 것만 돌려준다.
    shortcut: 키워드 겹침만 센다(벡터 검색 없음, 12/15 결정), 실제로 못 찾는 표현이 쌓이면 동의어·벡터 검색 검토."""
    tokens = re.findall(r"\w{2,}", query)
    until = "까지" in query
    found = [{"source_record_id": k["id"], "quote": k["condition"],
              "label": "ReRoute 예제 기준" if k["source"]["type"] == "team_rule" else k["source"]["title"],
              "_src": {k["id"]: k["condition"]}} for k in search_failure_knowledge(query, top_k=top_k)]
    mails = tools_read.sources()
    pool = [(_hits(s, tokens), rid, s.strip(), f"받은 메일, {tools_read._RECORDS.get(rid, {}).get('sender') or '발신자 미상'}", mails)
            for rid, body in mails.items() for s in _sentences(body)]
    for rid, b in (bookings or {}).items():  # 예약 메일은 일정 정보가 있는 한 줄만. 예약 이름도 함께 맞춰 본다
        src = {rid: b["body"]}
        # '몇 시까지'에는 영업시간·마감 줄이 픽업 시각 줄보다 맞는 답이다
        pool += [(_hits(f"{b['title']} {line}", tokens) + (until and bool(re.search(r"~|마감", line))), rid, line.strip(),
                  f"{b['title']} 예약 메일, 예약 당시 기준", src)
                 for line in b["body"].splitlines() if re.search(SCHEDULE_LINE, line) and "가림" not in line]
    pool.sort(key=lambda p: p[0], reverse=True)
    best = pool[0][0] if pool else 0
    own: list[dict] = []
    for score, rid, sentence, label, src in pool:
        if len(own) == top_k or score < best or not score:  # 가장 많이 맞은 문장만: 낱말 하나 겹친 엉뚱한 문장을 빼려고
            break
        if rid not in {c["source_record_id"] for c in own}:  # 메일 한 통에서 한 줄만
            own.append({"source_record_id": rid, "quote": sentence, "label": label, "_src": src})
    return [{k: v for k, v in c.items() if k != "_src"} for c in own + found  # 내 메일을 먼저
            if verify_citations({"citations": [c]}, c["_src"])["ok"]]


def _source_reply(citations: list[dict[str, str]]) -> str:
    """검증된 원문만 사용한다. 분야가 다른 추가 검색 결과는 접힌 출처에만 둔다."""
    if not citations:
        return NOT_FOUND
    sections = []
    notes: dict[str, list[str]] = {}
    topic = None
    booking = False
    for c in citations:
        label, quote = c["label"], c["quote"]
        if c["source_record_id"].startswith("FK-"):
            category = c["source_record_id"].split("-")[1]
            if topic and category != topic:
                continue
            topic = category
            heading = "예시 기준" if label.startswith("ReRoute 예제") else "참고 사항"
            notes.setdefault(heading, []).append(f"- {quote}")
        else:
            booking |= "예약 당시 기준" in label
            sections.append(quote)
    for heading, lines in notes.items():
        sections.append(f"## {heading}\n" + "\n".join(lines))
    sections.append("예약 메일은 예약할 때 기준이에요. 최신 일정은 내 일정에서 확인해 주세요."
                    if booking else "이번 여행에 적용되는 계산 결과는 내 일정에서 확인해 주세요.")
    return "\n\n".join(sections)


def _won(n: int) -> str:
    return f"{n // 10000}만 원" if n and n % 10000 == 0 else f"{n:,}원"


def _wanted(state: TripState, intent: Intent) -> datetime | None:
    """사용자가 말한 새 시각(여행 시간대). 분이면 원래 시각에서, 아니면 말한 시각."""
    item = next((i for i in state.items if i.id == intent.item_id), None)
    old_at = item and (getattr(item, "pickup_at", None) or getattr(item, "at", None))
    new = (add_minutes(parse_aware(old_at), intent.minutes) if old_at and intent.minutes
           else parse_aware(intent.at) if intent.at else None)
    return new.astimezone(ZoneInfo(state.tz)) if new else None


def _with_options(out: dict[str, Any], state: TripState, intent: Intent, now: datetime | None,
                  arrive: datetime | None = None) -> None:
    """#170: 말한 변경이 다른 일정과 부딪히면 풀 방법 후보를 붙인다(코드가 만들고 순위를 정한다).
    arrive: 늦는다는 신고에서 그 일정에 도착하는 시각. 이보다 이른 후보는 추천하지 않는다(#178)."""
    new = _wanted(state, intent)
    if new is None:
        return
    _, found = resolve.for_change(state, intent.item_id, new, now or datetime.now(UTC), not_before=arrive)
    if (more := resolve.text(found)):
        if out["card"]:
            out["card"]["text"] += more
        else:
            out["reply"] += more
        out["options"] = [o.as_dict() for o in found]
        out["_resume_edit"] = (intent.item_id, new.isoformat())


ORDINAL = r"(첫|두|세|1|2|3)\s*(?:번째|번)"


def pick_option(text: str, options: list[dict]) -> dict[str, Any] | None:
    """'첫 번째 걸로'·'2번으로': 직전에 보여 준 후보의 카드. 실행할 후보가 없으면 재조회를 안내한다."""
    # 말 전체가 고르는 말일 때만('환승 2번까지' 같은 다른 말을 고르기로 읽지 않게)
    m = re.fullmatch(ORDINAL + r"\s*(?:안|후보|거|걸)?\s*(?:으로|로)?\s*(?:해\s*줘|할게|해요|요)?\s*[.!]?", text.strip())
    if not m:
        return None
    if not options:
        return {"reply": "지금 선택할 수 있는 후보가 없어요. 원래 요청을 다시 보내 최신 후보를 확인해 주세요.",
                "card": None, "action": None}
    n = "첫두세".find(m[1]) if m[1] in "첫두세" else int(m[1]) - 1
    out: dict[str, Any] = {"reply": "", "card": None, "action": None}
    if n >= len(options):
        out["reply"] = f"후보는 {len(options)}개예요."
    elif not options[n]["passed"]:
        out["reply"] = f"{options[n]['label']}: {options[n]['reason']}"
    else:
        out["card"] = dict(options[n]["card"])
        out["_picked"] = n + 1
        action = out["card"]["action"]["type"]
        out["card"]["buttons"] = ["문의 시연" if action == "vendor_request" else "앱 일정에 반영", "취소"]
        out["reply"] = out["card"]["text"]
    return out


def _vendor_card(state: TripState, intent: Intent, now: datetime | None) -> dict[str, Any] | str:
    """업체 예약 변경 → 업체에 보낼 문자 초안 카드. 실제 발송은 없다(시연용 모의 발송)."""
    item = next(i for i in state.items if i.id == intent.item_id)
    name = item.display_name
    old_at = getattr(item, "pickup_at", None) or getattr(item, "at", None)
    if old_at and intent.minutes:
        new = add_minutes(parse_aware(old_at), intent.minutes)
    elif intent.at:
        new = parse_aware(intent.at)
    else:
        return f"{name}을(를) 언제로 바꿀지 알려 주세요."
    new = new.astimezone(ZoneInfo(state.tz))
    if new < _today(state, now):
        return f"{new:%m/%d %H:%M}은 이미 지난 시각이에요."
    old = f"{_hm(old_at, state, '%m/%d %H:%M')} → " if old_at else ""
    draft = f"[{name}] 예약 변경 요청드립니다. {old}{new:%m/%d %H:%M}(으)로 변경 가능할까요? 가능 여부 회신 부탁드립니다."
    moved = item.model_copy(update={"pickup_at": new.isoformat()} if getattr(item, "pickup_at", None) else {"at": new.isoformat()})
    warn = schedule.warning_text(schedule.conflicts(state, moved, now or datetime.now(UTC)))  # 늦은 인수 문의는 가능해 카드는 그대로
    hotel_checkin = None
    if item.type == "hotel":
        deadline = getattr(item, "checkin_until", None)
        if not deadline or new.astimezone(UTC) > parse_aware(deadline).astimezone(UTC):
            draft = f"[{name}] 안녕하세요. {new:%m/%d %H:%M}쯤 도착할 예정입니다. 이 시각에 체크인할 수 있을까요?"
            hotel_checkin = {"deadline": deadline, "estimated_arrival": new.isoformat(), "inquiry": draft}
    card = {"text": f"{name}은(는) 업체 예약이라 업체에 아래 문자를 보낼게요(시연용 모의 발송, 실제로 보내지 않아요).{warn}\n\"{draft}\"",
            "action": {"type": "vendor_request", "item_id": item.id, "text": draft}}
    if hotel_checkin is not None:
        card["hotel_checkin"] = hotel_checkin
    return card


def _self_delay(intent: Intent, state: TripState, now: datetime | None, out: dict[str, Any]) -> dict[str, Any]:
    """사람이 늦는 신고(#167): 코드가 계산하고, 위험한 첫 일정 하나에만 카드(약속은 늦추기, 렌터카는 업체 문의)."""
    if not intent.minutes or intent.minutes < 0:
        out["reply"] = "몇 분 정도 늦을까요? 예: '30분 늦어', '1시간 늦어'"
        return out
    reported_at = now or datetime.now(UTC)
    return delay_followup(state, reported_at, intent.minutes, out)


def delay_withdrawn(text: str) -> bool:
    """늦는다고 했던 말을 거두는 말: '이제 안 늦어', '늦는다고 한 거 취소해줘'. 묻거나 조건·다른 부탁이 섞이면 아니다."""
    t = " ".join(text.split())
    if re.search(r"늦는\s*(?:다고\s*(?:한|했던)\s*)?(?:거|것|말)\S*\s*(?:취소|없던)", t):
        return True
    return bool(re.match(r"(?:(?:아니|아|이제|이젠|다행히|나|난|나는|저|전|저는)[\s,]+)*"
                         r"(?:안\s*늦(?:어|을|는|었)|늦지\s*않(?:아|을|겠)|지각\s*안\s*(?:해|할)|제시간에\s*(?:도착|갈|가))", t)
                and not re.search(r"[?]|까요?$|나요?$|려면|하면|으면|지만|는데|말고|그리고|줘|주세요|바꿔|미뤄|옮겨|당겨", t))


def delay_followup(state: TripState, reported_at: datetime, minutes: int, out: dict[str, Any], *,
                   arrival: datetime | None = None, now: datetime | None = None,
                   item_id: str | None = None) -> dict[str, Any]:
    """신고 당시의 도착 예정 시각을 유지하며, 바뀐 일정과 남은 위험을 다시 비교한다.
    out["_delay"]: 기억해 둘 신고. 카드가 없어도 준다(늦지 않는다고 답한 뒤 일정을 바꿔도 다시 계산하게)."""
    impact = calc.person_delay(state, reported_at, minutes, arrival=arrival, first_id=item_id)
    if at := impact.new_times.get("delay_arrival"):
        first_id = item_id or next(k.removeprefix("arrive.") for k in impact.new_times if k.startswith("arrive."))
        out["_delay"] = {"reported_at": reported_at, "minutes": minutes, "arrival": at, "item_id": first_id}
    steps = "\n".join(f"• {s}" for s in impact.calc_steps)
    delay_impact = {"at_risk": impact.at_risk, "unconfirmed": impact.unconfirmed}
    out["_delay_impact"] = delay_impact
    guessed = calc.assumed_late(impact)
    maybe = [i.display_name for i in state.items if i.id in guessed]
    unsure = [i.display_name for i in state.items if i.id in impact.unconfirmed and i.id not in guessed]
    if calc.FLIGHT_NEXT in impact.calc_steps[:1] or not impact.at_risk:
        if calc.FLIGHT_NEXT in impact.calc_steps[:1]:
            out["reply"] = steps
        elif maybe:
            rest = f" {', '.join(unsure)}에 맞는지는 이동 시간을 몰라 확인이 필요해요." if unsure else ""
            out["reply"] = (f"{minutes}분 늦으면 앞 일정에 {schedule.DEFAULT_MIN}분 머문다고 볼 때 "
                            f"{', '.join(maybe)}에 늦을 수 있어요.{rest}\n{steps}")
        elif unsure:  # 이동 시간을 모르면 '괜찮다'고 하지 않는다
            out["reply"] = f"{minutes}분 늦으면 이동 시간을 몰라 {', '.join(unsure)}에 맞는지는 확인이 필요해요.\n{steps}"
        else:
            out["reply"] = f"{minutes}분 늦어도 다음 일정은 괜찮아요.\n{steps}"
        return out
    first = impact.at_risk[0]
    names = ", ".join(i.display_name for i in state.items if i.id in impact.at_risk)
    head = f"{minutes}분 늦으면 {names}에 문제가 생겨요.\n{steps}\n"
    if first in impact.unconfirmed:
        first_name = next(i.display_name for i in state.items if i.id == first)
        out["reply"] = head + f"{first_name}까지 이동 시간이나 도착 예정 시각을 확인해 주세요."
        return out
    target = impact.new_times.get(f"arrival.{first}")
    fix = Intent(kind="edit", item_id=first, at=target.isoformat() if target else None,
                 minutes=None if target else minutes)
    arrive = impact.new_times.get(f"arrive.{first}")
    done = respond(fix, state, now or reported_at, arrive=arrive,
                   offer_options=arrival is None and target is None and arrive is not None)
    if len(impact.at_risk) > 1:  # 첫 일정을 고치면 뒤 계산이 바뀐다: 카드는 1장, 나머지는 다시 계산
        head += "(이걸 바꾼 뒤 다시 계산해 드릴게요)\n"
    if done["card"]:
        done["card"]["text"] = head + done["card"]["text"]
        done["reply"] = done["card"]["text"]
    else:
        done["reply"] = head + done["reply"]
    done["_delay"], done["_delay_impact"] = out["_delay"], delay_impact
    return done


def _turned(item: Item, new: datetime, old: datetime, state: TripState) -> str:
    new = new.astimezone(ZoneInfo(state.tz))
    day = "%m/%d " if new.date() != old.date() else ""
    side = "같은" if new == old else "더 이른" if new < old else "더 늦은"
    return (f"{item.display_name}은(는) 지금 {old:{day}%H:%M}이고, 말씀하신 {new:{day}%H:%M}은 {side} 시각이에요. "
            f"일정은 바꾸지 않았어요. 바꿀 시각을 다시 알려 주세요. 예: '{item.display_name} 21시로 바꿔줘'")


def respond(intent: Intent, state: TripState, now: datetime | None = None,
            booking_cards: list[dict] | None = None, bookings: dict | None = None, *,
            offer_options: bool = True, text: str | None = None, arrive: datetime | None = None,
            news: dict | None = None) -> dict[str, Any]:
    """{reply, card, action}. bookings: 챗봇이 인용해도 되는 예약 메일(가린 글, booking_sources). booking_cards: 지금 유효한 예약 준비 카드(서버가 기록에서 읽어 넘김). card가 있으면 [바꾸기] 뒤에, action만 있으면 바로 실행할 사용자 이벤트."""
    out: dict[str, Any] = {"reply": HELP, "card": None, "action": None}
    pending = [p for p in state.proposals if p.status == "pending_approval"]
    flight = next((i for i in state.items if i.id == intent.item_id and i.type == "flight"), None)
    if intent.kind in ("approve", "reject") and flight:  # 항공편을 말했으면 항공편 제안만 본다(택시 제안을 대신 고르지 않게)
        flights = {a["id"] for a in state.alternatives if a.get("kind") == "flight"}
        pending = [p for p in pending if p.alternative_id in flights]
        if not pending:
            out["reply"] = "지금 승인·거절할 대체 항공편 제안이 없어요."
            return out
    if intent.kind in ("add", "edit") and intent.at and text:
        target = next((i for i in state.items if i.id == intent.item_id), None) if intent.kind == "edit" else None
        both = halves(text, intent.at, state, target, now)
        old = _item_at(target.id, state) if target else None
        if old and all(clock.against(clock.plain(text), x, old) for x in both or [parse_aware(intent.at)]):
            # "20:00으로 미뤄줘"인데 원래가 20:45: 시각과 방향 중 무엇이 맞는지 모르니 카드를 만들지 않고 다시 묻는다
            out["reply"] = _turned(target, both[0] if both else parse_aware(intent.at), old, state)
            return out
        if both:
            if len(both) > 1:
                return ask_half(clock.plain(text), target.display_name if target else intent.title or "새 일정", both, intent)
            intent.at = both[0].isoformat()
    match intent.kind:
        case "status":
            out["reply"] = status_text(state, intent.item_id, news)
        case "out_of_scope":
            out["reply"] = OUT_OF_SCOPE
        case "self_delay":
            return _self_delay(intent, state, now, out)
        case "booking_card":  # 읽기 전용: 실행 카드를 만들지 않는다. 결제·변경은 사용자가 직접
            cards = booking_cards or []
            out["booking_card"] = cards[0] if len(cards) == 1 else None
            out["reply"] = (f"{cards[0]['flight']}편 예약 준비 카드예요. 예시이며 항공권 변경은 직접 확인해 주세요." if len(cards) == 1
                            else "여러 항공편이 있어요. 비교 화면에서 원하는 편을 확인해 주세요." if cards
                            else "지금 확인할 대체 항공편 제안이 없어요.")
        case "ask":
            out["citations"] = find_sources(intent.query or "", state, bookings=bookings)
            out["reply"] = _source_reply(out["citations"])
            # 자료만 보여 주면 도착이 바뀌었다거나 결항됐다는 말과 늦는다는 말이 빠진다
            asked = _item_by_words(text or intent.query or "", state)
            untold = _no_ride_yet(state, news) or bool(news and news.get("at_risk") and not pending)  # 카드로 알리지 못한 소식
            if untold and (asked or "일정" in (text or "")):
                out["reply"] = f"{status_text(state, asked, news)}\n\n{out['reply']}"
        case "edit" if not intent.item_id:
            out["reply"] = "어떤 일정을 바꿀까요? 일정 이름과 함께 말씀해 주세요. 예: '약속 30분 늦춰줘'"
        case "edit":
            if not (intent.minutes or intent.at) and len(re.findall(CLOCK, clock.plain(text or ""))) > 1:
                out["reply"] = "몇 시로 바꿀지 다시 알려 주세요. 예: '약속 오후 9시로 바꿔줘'"
                return out
            changes = {"shift_min": intent.minutes} if intent.minutes else {"at": intent.at} if intent.at else {}
            r = schedule.edit_item(state, intent.item_id, changes, now or datetime.now(UTC))
            if r.vendor:
                card = _vendor_card(state, intent, now)
                if isinstance(card, str):
                    out["reply"] = card
                else:
                    out["card"] = card
                    if wanted := _wanted(state, intent):
                        out["_resume_edit"] = (intent.item_id, wanted.isoformat())
                    if offer_options:
                        _with_options(out, state, intent, now, arrive)
            elif not r.ok:
                out["reply"] = r.message
                if offer_options and "겹쳐" in r.message:
                    _with_options(out, state, intent, now, arrive)
            else:
                # 카드에는 미리 본 절대 시각과 그때의 버전을 담는다: 확인 시 '지금 + 분'으로 다시 계산하지 않게
                seen = next(i for i in state.items if i.id == intent.item_id)
                shown = next(i for i in r.state.items if i.id == intent.item_id)
                note, blocked = weather.option_check(state, seen, parse_aware(shown.at), now or datetime.now(UTC))
                if blocked:
                    out["reply"] = f"{note}. 시간 변경을 보류했어요."
                    return out
                message = f"{r.message} {note}." if note else r.message
                out["card"] = {"text": f"{message} {schedule.confirm_ask(r, intent.item_id)}",
                               "action": {"type": "edit_item", "item_id": intent.item_id, "changes": {"at": shown.at},
                                          "revision": seen.revision}}
                if offer_options:
                    _with_options(out, state, intent, now, arrive)
        case "add":
            item = {"name": intent.title, "at": intent.at}
            r = schedule.add_item(state, item, now or datetime.now(UTC))
            if not r.ok:
                out["reply"] = r.message
            else:
                out["card"] = {"text": f"{r.message} {schedule.confirm_ask(r, r.state.items[-1].id, '추가할까요')}",
                               "action": {"type": "add_item", "item": item}}
        case "unclear" if pending and text is not None and not _about_pending(text, state):
            out["reply"] = HELP + "\n승인을 기다리는 제안도 있어요. 정하셨으면 '승인해줘' 또는 '거절할게'라고 말씀해 주세요."
        case "unclear" if pending:
            out["reply"] = "제안을 승인할지 거절할지 분명하게 말씀해 주세요. 예: '승인해줘', '거절할게'"
        case "approve" | "reject" if not pending:
            out["reply"] = "지금 승인·거절할 제안이 없어요."
        case "approve" | "reject" if len(pending) > 1:  # 애매하면 실행하지 않고 되묻기
            out["reply"] = "어느 제안인가요? " + ", ".join(f"{p.proposal_id}({_alt_name(state, p.alternative_id)})" for p in pending)
        case "approve":
            p, alt = pending[0], intent.alternative_id
            if alt and alt != p.alternative_id:
                if alt not in {a["id"] for a in state.alternatives}:
                    out["reply"] = "그 이동 수단은 이번 대안 목록에 없어요."
                    return out
                out["card"] = {"text": f"{_alt_name(state, p.alternative_id)} 제안을 거절하고 {_alt_name(state, alt)}(으)로 고를까요?",
                               "action": {"type": "user_rejected", "proposal_ref": p.proposal_id, "reason": intent.reason or "custom",
                                          "chosen_instead": alt}}
            else:
                out["card"] = {"text": f"{_alt_name(state, p.alternative_id)} 이동 제안({p.proposal_id})을 승인할까요?",
                               "action": {"type": "user_approved", "proposal_ref": p.proposal_id}}
        case "reject":
            p = pending[0]
            out["card"] = {"text": f"{_alt_name(state, p.alternative_id)} 이동 제안({p.proposal_id})을 거절하고 기존 일정을 유지할까요?",
                           "action": {"type": "user_rejected", "proposal_ref": p.proposal_id, "reason": intent.reason or "custom"}}
        case "answer":
            if not any(n.get("question") == intent.field for n in state.notified):
                out["reply"] = "그 항목은 지금 묻지 않았어요. 필요하면 제가 먼저 여쭤볼게요."
            else:
                out["reply"] = "답을 반영해 다시 확인할게요."
                out["action"] = {"type": "user_answer", "field": intent.field, "value": intent.value}
        case "option":
            if not intent.name and intent.field in policy.OPTION_NAMES:  # 실제 모델이 옵션 이름을 field에 넣는 경우(12/16 실측)
                intent = intent.model_copy(update={"name": intent.field, "field": None})
            _, error = policy.set_user_option(state, intent.name or "", intent.value)  # 사본에만, 검사용
            if error:
                out["reply"] = error
            else:
                out["card"] = {"text": f"{_option_text(intent.name, intent.value)}(으)로 바꿀까요?",
                               "action": {"type": "set_option", "name": intent.name, "value": intent.value}}
    if out["card"]:
        out["reply"] = out["card"]["text"]
        out["card"]["buttons"] = ["바꾸기", "취소"]
    return out


def _option_text(name: str, value: Any) -> str:
    shown = _won(value) if name == "max_extra_cost" else value
    return f"{OPTION_LABEL.get(name, name)}을(를) {shown}"


def option_done_text(name: str, value: Any) -> str:
    return f"{_option_text(name, value)}(으)로 바꿨어요."


def preview_followup(text: str, previous: tuple | dict | None, state: TripState) -> str:
    """직전 가정 질문에서 생략한 대상과 체크인 관심사만 복원한다."""
    if not previous:
        return text
    if isinstance(previous, dict):
        shuttle = re.fullmatch(r"(?:아니[,]?\s*)?(?:짐|수하물)(?:이)?\s*(?:아니라|말고)\s*셔틀이?\s*(\d{1,3})\s*분\s*더\s*걸(?:린다고|려|리면)[?？.!]?", text.strip())
        if shuttle:
            return f"렌터카 셔틀이 {shuttle[1]}분 더 걸리면?"
        if "baggage_minutes" not in previous:
            return text
        remaining = re.fullmatch(r"(?:지금부터|앞으로)\s*(\d{1,3})\s*분(?:이야|이에요|더|더요)?[.!]?", text.strip())
        if remaining:
            return f"수하물 지금부터 {remaining[1]}분 걸리면 렌터카 인수 가능해?"
        follow = re.fullmatch(r"(?:아니|그럼)?\s*(총|전체|추가로?)?\s*(\d{1,3})?\s*(?:분)?\s*(더|추가|전체)?(?:이야|야|예요|이에요|걸려|걸려요)?[.!]?", text.strip())
        if not follow or not (follow[1] or follow[3]):
            return text
        total = follow[1] in ("총", "전체") or follow[3] == "전체"
        extra = follow[1] in ("추가", "추가로") or follow[3] in ("더", "추가")
        if total == extra:
            return text
        minutes = follow[2] or previous["baggage_minutes"]
        wait = f"총 {minutes}분" if total else f"{minutes}분 더"
        return f"수하물 {wait} 걸리면 렌터카 인수 가능해?"
    item_id, revision, hotel, verb = previous
    item = next((i for i in state.items if i.id == item_id and i.revision == revision
                 and i.status != "cancelled" and i.type == "appointment"), None)
    follow = re.fullmatch(r"(?:그럼|그러면|아니)?\s*(?:\d+\s*분\s*말고\s*)?(\d{1,3})\s*분(?:만)?\s*"
                          r"(미루면|늦추면|당기면)\s*(?:괜찮아|어때|될까)?[?？]?", text.strip())
    if not item or not item.name or _item_by_words(item.name, state) != item.id:
        return text
    if follow:
        minutes, verb = follow.groups()
    elif short := re.fullmatch(r"(?:그럼|그러면|아니)\s*(\d{1,3})\s*분(?:만)?[?？]", text.strip()):
        minutes = short[1]
    else:
        return text
    return f"{item.name} {minutes}분 {verb} {'체크인' if hotel else ''} 어때?"


def reply(text: str, state: TripState, mode: str | None, now: datetime | None = None,
          booking_cards: list[dict] | None = None, bookings: dict | None = None,
          options: list[dict] | None = None, reserve: Callable[[], bool] | None = None,
          news: dict | None = None) -> dict[str, Any]:
    """now: 여행 시나리오의 지금(지난 시각 검사·'내일' 계산). 없으면 실제 현재 시각.
    options: 직전에 보여 준 충돌 해결 후보(#170). '첫 번째 걸로'면 AI 없이 그 카드를 띄운다."""
    if half := half_answer(text, options):
        text = half["said"]
        if half["intent"]:
            intent = Intent(**half["intent"])
            return {**respond(intent, state, now, booking_cards, bookings, text=text, news=news),
                    "intent": intent.model_dump(exclude_none=True), "by": "rules", "llm_calls": 0}
    if (revision := _edit_revision(text, state)) and revision[1]:
        return {"reply": revision[1], "intent": {"kind": "unclear"}, "card": None, "action": None,
                "by": "rules", "llm_calls": 0}
    estimate = baggage_pickup(text, state, now)
    if isinstance(estimate, int):
        return {"reply": f"{estimate}분은 짐을 찾는 데 걸리는 전체 시간인가요, 기존 예상보다 더 기다리는 시간인가요?",
                "_preview": {"baggage_minutes": estimate}, "card": None, "action": None,
                "intent": {"kind": "ask", "query": text}, "by": "rules", "llm_calls": 0}
    if estimate:
        return {"_preview": {"pickup": True}, "reply": estimate, "card": None, "action": None, "intent": {"kind": "ask", "query": text},
                "by": "rules", "llm_calls": 0}
    # 가정 질문은 승인 후보나 직전 선택지를 실행하는 명령으로 해석하지 않는다.
    preview = re.fullmatch(r"(.+?)\s*(\d+)\s*분(?:만)?\s*(?P<verb>미루면|늦추면|당기면)(?P<question>.*(?:[?？]|괜찮아|될까|어때))", asked := clock.plain(text.strip()))
    if preview or re.search(r"(?:타는|가는|이용하는)\s*(?:게|편이)\s*(?:더\s*)?나을까", text):
        message = "이동 수단은 바꾸지 않았어요. 비용과 도착 시간 중 어떤 게 더 중요한가요?"
        context = {}
        if preview:
            item = _item_by_words(preview[1], state)
            message = "어떤 일정을 옮겼을 때가 궁금하세요? 일정은 변경하지 않았어요."
            shift = int(preview[2]) * (-1 if preview["verb"] == "당기면" else 1)
            if item and _minutes_in_clock(text, asked, preview.start(2), item, state, now):  # '21시 30분 미루면': 30분이 아니라 21:30으로
                said = clock.target(asked)
                base = _today(state, now) if any(w in asked for w in DAYS) else _when_base(item, state, now)
                at = _clock_at(asked, base, said) if said else None
                both = halves(asked, at, state, next(i for i in state.items if i.id == item), now) if at else []
                new, old = both[0] if both else at and parse_aware(at), _item_at(item, state)
                turned = bool(new and old) and clock.against(asked, new, old)
                shift = int((new - old).total_seconds() // 60) if new and old and len(both) < 2 and not turned else 0
                message = (_turned(next(i for i in state.items if i.id == item), new, old, state) if turned
                           else "몇 시로 옮길지 오전·오후와 함께 다시 알려 주세요. 일정은 변경하지 않았어요.")
            if item and 1 <= abs(shift) <= 1440:
                result = schedule.edit_item(state, item, {"shift_min": shift}, now or datetime.now(UTC))
                message = f"일정 변경 없이 계산한 결과예요. {result.message}"
                if result.ok:
                    hotel = bool(re.search(r"호텔|숙소|체크인", preview["question"]))
                    if hotel:
                        message += hotel_slack(state, item, shift)
                    current = next(i for i in state.items if i.id == item)
                    context["_preview"] = (item, current.revision, hotel, preview["verb"])
        return {**context, "reply": message, "card": None, "action": None, "intent": {"kind": "ask", "query": text},
                "by": "rules", "llm_calls": 0}
    if (picked := pick_option(text, options or [])) is not None:
        return {**picked, "intent": {"kind": "pick"}, "by": "rules", "llm_calls": 0}
    intent, by, calls = interpret(text, state, mode, now, reserve)
    return {**respond(intent, state, now, booking_cards, bookings, text=text, news=news), "intent": intent.model_dump(exclude_none=True), "by": by, "llm_calls": calls}
