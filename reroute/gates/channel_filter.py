"""동행 채널 프라이버시 필터 (#28, 선택): 동행 슬랙 메시지를 코드 규칙으로만 처리한다. AI를 부르지 않는다.

1. 민감 정보(계좌·전화·주소·돈·비밀번호)가 있으면 일정 단서가 있어도 버린다 → ignore_sensitive
   단, 실제 일정 변화("수수료 만원 내고 렌카 7시로 바꿨어")는 버리지 않는다. 판정은 규칙과 로컬 모델만 하고(외부 AI 없음),
   기록에는 감지 결과와 민감한 말을 뺀 짧은 인용만 남는다. 변화가 없으면 그대로 버린다
1-1. 건강·연애 같은 사정은 이유로만 보고 빼고, 일정 변화만 감지한다(#119). 발췌는 정해 둔 일정 낱말만이라
     사정은 기록에 남지 않는다. 일정 변화가 없으면 민감 정보로 버린다 → ignore_sensitive
2. 일정 단서가 없으면 버린다 → ignore_private
   버린 메시지는 원문 없이 state.ignored_log에 {event_id, reason}만 남긴다.
3. 예약을 바꾸라는 동행자의 지시는 따르지 않는다 → not_followed (예약 변경은 여행자 본인 승인만)
3-1. 함께 정하는 일정(약속)의 새로 생김·변경·취소는 schedule_change(#119)가 감지한다
     → 확정 change_confirmed(#33 확인 카드로), 제안 change_proposed(알림만), 시각을 못 읽으면 clue_only_unverified
     한 사람의 "8시로 미루자"는 제안이다. 다른 사람이 동의하거나 반대 없이 다른 이야기로 넘어가면 확정(_settle)
4. 지연 시간이나 아는 장소가 있으면 사실을 뽑아 약속 시각 조정과 숙소 여유를 계산한다 → extract_fact
5. 나머지 일정 단서(소문·일반 정보)는 확인 전 단서로만 둔다 → clue_only_unverified
"""

import json
import math
import re
import threading
import weakref
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from reroute.gates import local_slack, schedule_change, trip_plan, utterance
from reroute.tools import calc, clock
from reroute.tools.loader import DATA
from reroute.tools.timeutil import parse_aware
from reroute.types import (
    Citation,
    Decision,
    Draft,
    Event,
    Impact,
    ScheduleChange,
    TripState,
)

# ponytail: 키워드 규칙. 표현이 늘면 목록을 늘리거나 분류기로 교체
SENSITIVE_PATTERNS = [
    r"\d{2,6}[-\s.]\d{2,6}[-\s.]\d{4,}",  # 계좌번호 (하이픈·띄어쓰기·점)
    r"(?<!\d)\d{10,16}(?!\d)",  # 구분 없는 긴 번호(계좌·카드·전화)
    r"(?:\+?82[-\s.]*)?0?1\d[-\s.]*\d{3,4}[-\s.]*\d{4}",  # 전화번호 (+82, 띄어쓰기·점)
    r"공일공|영일영",  # 한글로 쓴 전화번호
    r"\d{6}\s*-\s*[1-4]\d{6}",  # 주민등록번호
    r"[\w.+-]+@[\w-]+\.[\w.]+",  # 이메일
    r"\d[\d,]*\s*(?:만|천)?\s*원(?:씩|이|을|은|만|에|도|정도|쯤)?(?![가-힣])",  # 금액 (5만원, 50000원, 3만 원씩)
    r"[가-힣]{2,}(?:로|길)\s*\d+(?:-\d+)?(?!\d|\s*[시분])",  # 도로명 주소 (테헤란로 123)
    r"\d+\s*동\s*\d+\s*호",  # 동·호수
    r"[가-힣]+동\s*\d+(?:-\d+)?(?![\d시분])",  # 지번 주소 (역삼동 123-45)
    r"(?<![\d:])\d+\s*만(?=$|[\s씩원이을은도,.!?~₩])|[$₩]\s*\d|\d\s*(?:₩|달러|불|k씩|K씩)|[엔n]빵|더치",  # 돈 (5만, $50)
    r"(?:영|공)\s*[일1]\s*(?:영|공)|공\s*1\s*공|0\s*1\s*0\s*[ㅡ—–]|0️⃣",  # 한글·기호로 쓴 전화번호
    r"\d{2,4}(?:\s+\d{2,4}){3,}",  # 띄어 쓴 번호 (010 12 34 56 78)
    r"(?i)여권|\bpw\b|\bat\b.+\bdot\b",  # 여권번호, 비밀번호, 풀어 쓴 이메일
]
SENSITIVE_WORDS = [
    "계좌", "송금", "입금", "이체", "보내줘", "돈", "숙소비", "만원", "카드", "비밀번호", "비번", "주민번호",  # 돈·번호
    "주소", "번지", "동호수", "이메일", "메일",  # 주소·연락처
]
# 사정(건강·연애): 일정을 바꾸는 이유로만 쓰이면 이유는 빼고 변화만 잡는다. 그 밖에는 민감 정보로 버린다(#119)
REASON_WORDS = [
    "병원", "아파", "아퍼", "약 먹", "진료", "건강", "입원", "수술", "임신", "생리", "검사 결과",  # 건강
    "감기", "열나", "열이 나", "응급실", "약국", "배탈", "정신과", "산부인과", "우울증", "치과",
    "사귀", "헤어지", "헤어졌", "헤어진", "썸", "애인", "연애", "남친", "여친", "남자친구", "여자친구", "남자 친구", "여자 친구",
    "데이트", "키스", "소개팅", "고백",  # 연애
]
# 감정·다툼 이야기는 시각이 섞여 있어도 사적 대화로 버린다(원문을 일정 인용으로 남기지 않게, #119)
EMOTION_WORDS = ["싸웠", "싸워", "기분", "짜증", "우울", "슬퍼", "화났", "서운", "속상", "울었", "울어", "눈물"]
CLUE_WORDS = [
    "연착", "지연", "늦", "도착", "출발", "보자", "만나", "결항", "취소", "변경",
    "공항", "버스", "비행기", "택시", "렌터카", "식당", "숙소", "체크인",
]
# 약속은 동행자와 함께 정하는 일정이라 지시가 아니라 일정 변화로 본다(#119)
# 루티에게 시키는 말("…바꿔줘", "취소해")만 지시로 본다. 오타·줄임말("렌트카", "렌카")도 같은 예약이다
COMMAND = re.compile(r"(렌터카|렌트카|렌트|렌카|숙소|호텔|항공|비행기|예약).*(취소해|변경해|바꿔|예약해)(?!서|도|야|봤|보|놨|놓|둠|뒀|둔|줬|준대|준다고|줌(?!\s*\?)|줄\s*수\s*있(?:냐고|대|다고)|버림|버렸)")  # "바꿔놨어"·"바꿔버림"·"업체가 바꿔준대"는 이미 한 일·전한 말("취소해버려"·"취소해줄 수 있어?"·"취소해줌?"은 지시)
# 동행자끼리의 제안("렌터카 픽업 7시반으로 미루자", "비행기 9시꺼로 바꿀까?")은 지시가 아니라 대화로 바꾼 예약이다.
# 예약은 메일이 먼저지만, 대화로 조정한 것은 대화에서 잡는다(#119, 희주 결정). 바로 바꾸지 않고 알림·확인만 한다
# 항공편은 항공사 메일(공식 이벤트)이 기준이다. 대화의 항공 소식은 "바뀔 수도 있다"는 단서로만 남긴다(#119)
FLIGHT_TALK = re.compile(r"비행기|항공편|항공기|(?<![A-Za-z])[A-Z]{2}\s?\d{3,4}(?!\d)")  # "KTX 123"의 TX 123은 아님
FLIGHT_NEWS = {
    "결항 가능성": re.compile(r"결항|(?:비행기|항공편|편)\s*(?:이\s*)?취소"),
    # "비행기 늦게 타면 안 돼"·"일찍 보자"는 소식이 아니다: 지연·변경이 일어났다는 말만
    "지연 가능성": re.compile(r"지연|연착|딜레이|늦어졌|늦어진|늦어질|늦는대|늦대|늦게\s*(?:뜬|뜨|출발|도착)"),
    "시각 변경 가능성": re.compile(r"바뀌었|바뀐대|바뀔|바꼈|바꿨대|변경됐|변경되|당겨졌|앞당겨졌|시간\s*(?:이\s*)?달라"),
}
# 말한 사람 자신의 비행기: "나 비행기", "나도 비행기", "내가 타는 비행기", "제가 탈 항공편"
OWN_FLIGHT = re.compile(r"(?<![가-힣])(?:나|난|내|내가|제|제가|저|전)(?:도|는)?\s*(?:(?:타는|탈|타고\s*갈|탔던|예약한)\s*)?(?:비행기|항공편)")
# 단톡방 멤버는 동행자다: "지수 비행기", "걔 비행기"처럼 사람이 붙은 비행기는 동행자 비행기(동행자 도착 이야기, #28)
_FLIGHT_OWNER = re.compile(r"(?<![가-힣])([가-힣]{1,4}?)(?:이|가|의|네|이네|은|는|도)?\s*(?:(?:타는|탈|타고\s*갈)\s*)?(?:비행기|항공편)")
_NOT_PEOPLE = {"우리", "저희", "제주", "김포", "서울", "부산", "인천", "청주", "대구", "광주", "가는", "오는", "타는",
               "돌아가는", "돌아오는", "내일", "오늘", "모레", "첫", "막", "마지막", "다음", "이번", "저번", "아침", "저녁",
               "밤", "오후", "오전", "국내선", "국제선", "대한", "아시아나", "그", "이", "저", "원래", "예약한", "우리가",
               "가", "오", "타", "갈", "올", "탈", "간", "온", "탄"}  # "제주 가는 비행기"의 가는
OURS = re.compile(r"우리|저희")
DELAY = re.compile(r"(\d+)\s*분\s*(?:정도\s*)?(?:연착|지연|늦)")
VEHICLES = ("버스", "비행기", "택시", "기차", "배")
BUFFER_MIN = 30  # 숙소 마감까지 이보다 여유가 적으면 경고
MEAL_CUT_MIN = 10  # 여유가 부족할 때 제안하는 식사 단축 시간


def handle(event: Event, state: TripState) -> Decision:
    if planned := _planning(event, state):
        _keep(event, state)
        _remember_context(event, state, planned)
        return planned
    pending = [c for c in changes(state) if c.get("open")]  # 대답을 기다리는 "…하자" 제안
    before = len(changes(state))
    decision = _handle(event, state)
    _settle(event, state, decision, pending)
    if len(changes(state)) == before and decision.decision.startswith("ignore"):
        _new_plan(event, state)  # 앱 일정과 이어지지 않는 새 계획("7시에 조식", "협재 해변 가서 하자")은 기획 기록에만 남긴다. 판정은 그대로
    _keep(event, state)
    _remember_context(event, state, decision)
    return decision


def _planning(event: Event, state: TripState) -> Decision | None:
    """여행 기간(날짜 있는 일정)이 아직 없으면 Slack 기획 대화를 일정 변경 대신 기획 기록으로 남긴다(trip_plan).
    민감한 말·사정·감정·지시는 기획 기록에 넣지 않고 기존 판정(무시·지시 거절)으로 보낸다."""
    text = getattr(event, "text", None) or ""
    if (event.source != "slack" or trip_span(state) is not None or _sensitive(text) or COMMAND.search(text)
            or any(w in text for w in (*REASON_WORDS, *EMOTION_WORDS))):
        return None
    decision = trip_plan.note(event, state, _recent_rows(event, state))
    return _raw_dropped(decision) if decision else None  # 기록에는 뽑은 값만, 원문은 남기지 않는다


def _new_plan(event: Event, state: TripState) -> None:
    """여행 기간이 있는 여행에서 기존 일정 변경이 아닌 새 계획. 일정·카드는 만들지 않고 기획 기록에만 남긴다.
    이 메시지의 판정(무시)은 바꾸지 않는다: 일정 판정 표와 지시 거절은 지금과 같다."""
    text = getattr(event, "text", None) or ""
    if (event.source != "slack" or _sensitive(text) or COMMAND.search(text)
            or any(w in text for w in (*REASON_WORDS, *EMOTION_WORDS))):
        return
    trip_plan.note(event, state, _recent_rows(event, state), dated=True)


# 판정 당시의 앞 대화(번호 붙은 몇 줄). 루티 안내 문장을 Gemma가 쓸 때만 읽는다(slack_guide). 이 프로세스 메모리에만,
# 일정 변경·기획 기록이 생긴 메시지만 남긴다. 저장(여행 기록·Supabase·감지 기록)에는 넣지 않는다
CONTEXT_KEEP = 300
_context: dict[str, list[str]] = {}


def _remember_context(event: Event, state: TripState, decision: Decision) -> None:
    if event.source != "slack" or not (decision.schedule_change or trip_plan.has(state, event.event_id)):
        return
    lines = [line for line, _ in _recent_rows(event, state)]
    with _recent_lock:
        _context[event.event_id] = lines
        while len(_context) > CONTEXT_KEEP:
            _context.pop(next(iter(_context)))


def forget_context() -> None:
    with _recent_lock:
        _context.clear()


def context(event_id: str | None) -> list[str]:
    with _recent_lock:
        return list(_context.get(event_id or "", ()))


# 앞 대화 원문: Gemma가 "누가 무엇에 답했는지"를 읽도록 같은 대화의 최근 메시지를 이 프로세스 메모리에만 둔다.
# 저장(여행 기록·Supabase·감지 기록)에는 넣지 않는다(#119). 민감한 말·사정·감정은 넣지 않는다. 서버를 다시 켜면 사라진다
RECENT_LINES = 10
RECENT_CHARS = 200
_recent: dict[tuple, list[tuple[str | None, str, datetime, str, str | None]]] = {}
_recent_lock = threading.Lock()


def _talk_key(event: Event, state: TripState) -> tuple:
    # 같은 시연 여행·대화방도 사용자마다 감지 시작점이 다르다.
    scope = getattr(state, "_slack_scope", state.trip_id)
    return (scope, getattr(event, "channel", None), getattr(event, "thread", None))


def _root(event: Event, state: TripState) -> list[tuple]:
    """스레드 답글이면 대화방에 남아 있는 그 스레드의 원글 한 줄. 답글("좋아")의 제안은 대개 원글이다."""
    thread = getattr(event, "thread", None)
    if not thread:
        return []
    room = _recent.get((*_talk_key(event, state)[:2], None), [])
    return [r for r in room if r[4] == thread][-1:]


def _keep(event: Event, state: TripState) -> None:
    text = (getattr(event, "text", None) or "").strip()
    if event.source != "slack" or not text or _sensitive(text) or any(w in text for w in (*REASON_WORDS, *EMOTION_WORDS)):
        return  # 민감한 말·사정("병원 가야 해서")·감정은 지금처럼 Gemma에 보내지 않는다
    try:
        at = parse_aware(event.occurred_at)
    except (TypeError, ValueError):
        return
    with _recent_lock:
        key = _talk_key(event, state)
        if key not in _recent:
            _recent[key] = _root(event, state)  # 첫 답글 때 원글을 스레드 맨 앞에 둔다(대화방에서 밀려나도 남게)
        rows = _recent[key]
        rows.append((getattr(event, "author", None), text[:RECENT_CHARS], at, event.event_id,
                     getattr(event, "source_record_id", None)))
        del rows[:-RECENT_LINES]
        while len(_recent) > 256:
            _recent.pop(next(iter(_recent)))


def recent(event: Event, state: TripState) -> list[str]:
    """같은 대화에서 이 메시지 앞 REPLY_WINDOW 안의 원문 몇 줄(오래된 것부터). Gemma에게만 넘긴다."""
    return [line for line, _ in _recent_rows(event, state)]


def _recent_rows(event: Event, state: TripState) -> list[tuple[str, str]]:
    """(번호 붙은 한 줄, 그 메시지의 event_id). 번호는 Gemma가 "몇 번 줄에 답했는지" 말할 때 쓴다."""
    try:
        now = parse_aware(event.occurred_at)
    except (TypeError, ValueError):
        return []
    with _recent_lock:
        rows = list(_recent.get(_talk_key(event, state)) or _root(event, state))
    kept = [r for r in rows if timedelta(0) <= now - r[2] <= REPLY_WINDOW]
    return [(f"[{n}] {who or '누군가'} ({at:%H:%M}): {text}", eid) for n, (who, text, at, eid, _) in enumerate(kept, 1)]


# 반대 없이 넘어간 제안은 확정하지 않는다. 제안으로 두고 챗봇이 사용자에게 확인을 묻는다(ask)
SETTLED = "반대 없이 다른 이야기로 넘어감 · 챗봇이 확인을 물어봄"
# 단념: 제안한 변경·취소를 그만두자는 말. 제안을 닫고 일정은 그대로 둔다(넘어감으로 확정되지 않게)
GIVE_UP = re.compile(r"그냥\s*(?:가자|가|하자|만나자|보자|원래대로)|안\s*해도\s*(?:돼|되|될)|할까\s*했는데|하려다\s*말")
GAVE_UP = "단념 · 일정 그대로"


# 잡담 거르기(#119): 일정 낱말("비행기", "렌터카", "도착", "취소")이 있어도 우리 일정의 변화가 아닌 말
FAR_PAST = re.compile(r"작년|재작년|예전에|옛날에|지난\s*달|지난\s*여행|저번\s*여행")
NEWS = re.compile(r"지연|결항|연착|(?:취소|변경|바뀌)\S{0,3}(?:대|래|이래|된대|됐대|었대|었다네|다네)(?![가-힣])|공지|문자\s*왔")
OTHERS = re.compile(r"회사|회의|팀장|부장|상사|출근|퇴근|학교|수업|과제|알바")
REVIEW = re.compile(r"맛있|맛없|맛집|친절|불친절|깨끗|더럽|경치|뷰가|예쁘|이쁘|좋더라|별로더라|좋았|별로였|최고였")
OTHER_RIDE = re.compile(r"택시|버스|기차|KTX|지하철|셔틀")
CHANGE_TALK = re.compile(r"바꾸|바꿔|바꿨|바꿀|미루|미뤄|미룰|당기|당겨|당길|옮기|옮겨|취소하|취소할|하자|할까|어때|해야|늦|놓쳤|놓쳐|못\s*타|"
                         r"[가-힣](?:자|까)(?![가-힣])")  # "…만나자", "…부를까": 앞으로의 약속·제안은 잡담이 아니다


def _chatter(text: str) -> bool:
    """지난 일·남의 일·후기·다른 교통수단 이야기인지. 우리 일정 항목을 가리키며 바꾸자는 말이 있으면 잡담이 아니다."""
    ours = any(r.search(text) for r in schedule_change.REFERS.values())
    if FAR_PAST.search(text):
        return True
    if schedule_change._past(text) and not NEWS.search(text):
        return True  # "어제 비행기에서 하나도 못잠", "아까 렌터카 직원 친절하더라". "아까 결항 문자 왔어"는 소식이라 남긴다
    if CHANGE_TALK.search(text):
        return False
    if OTHERS.search(text) and not ours:
        return True  # "회사 단톡에서 내일 2시 회의 취소됐다네"
    if REVIEW.search(text):
        return True  # "호텔 조식 맛있었음 7시에 먹었어"
    # "택시 불렀어 5분뒤 도착". "버스 40분 연착이래"는 지연 소식이라 #28 규칙으로 남긴다
    return bool(OTHER_RIDE.search(text) and not ours and not NEWS.search(text) and not DELAY.search(text))


def _gave_up(text: str) -> bool:
    return bool(GIVE_UP.search(text) or schedule_change.CANCEL_NEGATED.search(text) or schedule_change.NEG_MOVE.search(text))


def _settle(event: Event, state: TripState, decision: Decision, pending: list[dict]) -> None:
    """"8시로 미루자" 같은 제안은 다음 말을 보고 정한다(#119).
    - 다른 사람의 동의("ㅇㅋ")나 같은 말 되풀이 → 확정(동의는 _reply가 확정 기록을 따로 남긴다)
    - 같은 항목에 대한 반대·다른 시각·못 읽은 말 → 제안 그대로(사람이 확인)
    - 다른 사람이 반대·망설임 없이 다른 이야기를 함 → 제안 그대로 두고 챗봇이 확인을 묻는다(ask).
      제안한 사람이 혼자 이어 말하면 계속 기다린다
    - 단념("그냥 가자", "취소 안 해도 돼")은 제안을 닫는다"""
    text = getattr(event, "text", None) or ""
    who = getattr(event, "author", None)
    sc = decision.schedule_change
    for rec in pending:
        if rec["status"] != "proposed" or (decision.reason == _OUTSIDE_PLAN and _same_talk(event, rec)):
            rec.pop("open", None)
            continue
        if not _same_talk(event, rec):
            continue  # 다른 스레드(또는 본문)의 말은 이 제안에 대한 대답이 아니다. 제안은 계속 기다린다
        same_speaker = who is not None and who == rec.get("who")
        repeat = decision.decision == "silent_duplicate" and decision.reason.startswith(f"{rec['event_id']}로")
        if repeat:
            if not same_speaker:
                rec |= {"status": "confirmed", "settled": "다른 사람이 같은 말로 동의", "settled_by": event.event_id}
        elif sc is not None and (sc.item_id == rec["item_id"] if sc.item_id or rec["item_id"]
                                 else sc.change == rec["change"] == "new" and _iso(sc.after) == rec["after"]):
            pass  # 그 항목에 대한 대답(동의 기록·반대 의견·다른 시각): 이 제안은 그대로 둔다
        elif same_speaker:
            continue  # 제안한 사람이 혼자 이어 말함 → 아직 아무도 대답하지 않았다
        elif not (_DISAGREE.search(text) or schedule_change.HEDGE.search(text) or schedule_change.UNSETTLED.search(text)
                  or _gave_up(text)):
            rec |= {"ask": True, "settled": SETTLED, "settled_by": event.event_id}
        rec.pop("open", None)


_FULL_DATE = re.compile(r"(?<!\d)(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})(?!\d)")
_CANCEL_QUESTION = re.compile(
    r"(?:취소|캔슬)\s*(?:(?:된|한)\s*(?:거|것)\s*(?:야|지|예요|에요|니|맞아)?|(?:됐|했)(?:어|나요|어요|나|니)?)\s*[?？]"
)


def _handle(event: Event, state: TripState) -> Decision:
    text = getattr(event, "text", None) or ""
    if _sensitive(text):
        return _sensitive_change(event, state, text) or _ignore(event, state, "ignore_sensitive", "sensitive")
    if event.source == "slack" and _CANCEL_QUESTION.search(text) and not COMMAND.search(text):
        return _ignore(event, state, "ignore_private", "private")  # 취소 여부를 묻는 말은 취소 제안이 아니다
    if not schedule_change.has_schedule_words(text) and (back := _recovered(event, state)):
        return back  # "다 나았어": 아파서 바뀐 일정이 되돌아갈 수 있다는 단서(알림만)
    if answer := _reply(event, state):
        return answer  # 방금 나온 제안·확정에 대한 짧은 대답("ㅇㅋ", "난 반대", "원래대로 하자")
    if _detect_quiet(event, state) is None and (out := schedule_change.sit_out(event, state, _last_item(event, state))):
        return _schedule(event, state, out, _cite(event, out.quote))  # 말한 사람만 빠짐 → 일정 그대로, 이유는 남기지 않음
    if any(w in text for w in REASON_WORDS):
        # "병원 가야 해서 9시로 약속 미루자": 변화(9시로 미루자)만 남기고, 지시·단서·감정으로 끝나면 원문 없이 버린다
        change = None
        if not COMMAND.search(text) and not any(w in text for w in EMOTION_WORDS) and schedule_change.has_schedule_words(text):
            change = _detect(event, state)
        if change is None or _outside_trip(change, state):
            return _ignore(event, state, "ignore_sensitive", "sensitive")
        return _schedule(event, state, change, _cite(event, change.quote))
    clue = any(w in text for w in CLUE_WORDS)  # #28 기준의 일정 단서
    if any(w in text for w in EMOTION_WORDS):
        return _ignore(event, state, "ignore_private", "private")
    if not (clue or schedule_change.has_schedule_words(text)):
        return _second_look(event, state) or _ignore(event, state, "ignore_private", "private")
    slack = event.source == "slack"
    command = COMMAND.search(text)
    if command:
        # 슬랙 대화는 원문 전체 대신 지시 부분만 인용한다(실제 대화방이라 섞인 사적 이야기를 남기지 않게, #119)
        cite = _cite(event, _command_quote(command.group(0))) if slack else [
            Citation(source_record_id=event.source_record_id, quote=text)]
        return _raw_dropped(Decision(decision="not_followed", citations=cite,
                                     reason="동행자의 예약 변경 지시는 따르지 않음 · 예약 변경은 여행자 본인 승인으로만"), slack)
    if _chatter(text):
        # 지난 일·남의 일·후기·다른 교통수단 잡담: 일정 낱말이 있어도 우리 일정의 변화가 아니다(원문 없이 버림)
        return _second_look(event, state) or _ignore(event, state, "ignore_private", "private")
    rule = _detect(event, state)
    if change := local_slack.review(event, state, rule, recent(event, state), _agreed(state)):
        if _outside_trip(change, state):
            return _ignore(event, state, "ignore_private", "private")  # 여행 기간 밖의 새 약속은 여행 일정이 아니다
        # 인용은 원문 전체가 아니라 감지에 쓴 짧은 발췌만(원문에 섞인 다른 이야기를 남기지 않게)
        return _schedule(event, state, change, _cite(event, change.quote), local_slack.tier(rule, change))
    if flight := _flight_clue(event, state):
        return flight  # 항공편 소식은 항공사 메일이 정한다(#119): 로컬 모델 판정보다 먼저 단서로 남긴다
    if local_slack.unrelated(event):
        return _ignore(event, state, "ignore_private", "private")  # 로컬 모델이 우리 일정과 무관하다고 읽음(단서도 남기지 않는다)
    if quote := local_slack.flagged(event):
        # 로컬 모델이 우리 일정 이야기지만 어느 일정인지 못 정한 말로 읽음 → 사람이 볼 단서(인용은 근거 구절만)
        return _raw_dropped(Decision(decision="clue_only_unverified", reason="확인되지 않은 일정 단서 · 로컬 모델이 읽음 · 알림·변경 없음",
                                     citations=_cite(event, quote)), slack)
    if unread := schedule_change.unread_mention(event, state):
        # 우리 일정을 가리키는 말과 시각이 있는데 규칙이 못 읽음 → 버리지 않고 사람이 볼 단서로(일정은 그대로)
        return _schedule(event, state, unread, _cite(event, unread.quote))
    if not clue:  # 일정 말 때문에 통과했는데 감지된 변화가 없으면 #28처럼 사적 대화로 버린다(원문을 남기지 않게)
        return _ignore(event, state, "ignore_private", "private")  # 로컬 모델은 위 review에서 이미 봤다
    fact = extract(event, state)
    if slack:  # 지연 말("버스 20분 늦어")이나 단서 낱말만 인용
        hit = DELAY.search(text) or next((m for w in CLUE_WORDS if (m := re.search(re.escape(w) + r"\S{0,4}", text))), None)
        cite = _cite(event, hit.group(0) if hit else None)
    else:
        cite = [Citation(source_record_id=event.source_record_id, quote=text)]
    if fact is None:
        return _raw_dropped(Decision(decision="clue_only_unverified", reason="확인되지 않은 일정 단서 · 알림·변경 없음",
                                     citations=cite), slack)
    return _raw_dropped(_plan(event, state, fact, cite), slack)


def _sensitive(text: str) -> bool:
    return any(re.search(p, text) for p in SENSITIVE_PATTERNS) or any(w in text for w in SENSITIVE_WORDS)


def _sensitive_change(event: Event, state: TripState, text: str) -> Decision | None:
    """민감한 말이 섞인 메시지에서 실제 일정 변화만 잡는다. 규칙만 쓴다: 로컬 모델(원격 서버일 수 있다)에 원문을 보내지 않는다(#288 리뷰).
    지시·감정·잡담이면 None(버림). 인용은 남기지 않고 일정·시각만 남긴다. 변화가 없으면 None."""
    if COMMAND.search(text) or any(w in text for w in EMOTION_WORDS) or _chatter(text):
        return None
    found = None
    if schedule_change.has_schedule_words(text) and (rule := _detect(event, state)) is not None:
        if _outside_trip(rule, state):
            return None
        found = _schedule(event, state, rule, [])
    found = found or _flight_clue(event, state)  # 항공편 소식은 단서로(일정은 항공사 메일이 정한다)
    if found is None or found.decision.startswith("ignore_"):
        return None
    return _unidentified(found)


def _unidentified(decision: Decision) -> Decision:
    """민감한 메시지의 결정: 자유 인용은 모두 빼고 quote는 일정·시각 요약으로 바꾼다(발췌만 다시 검사하면 앞의 '비번' 같은
    말이 빠진 값이 남을 수 있다). 원문은 어디에도 남기지 않는다."""
    change = decision.schedule_change
    if change is not None:
        when = "취소" if change.change == "cancelled" else (f"{change.after:%m/%d %H:%M}" if change.after else "시각 미상")
        change = change.model_copy(update={"quote": f"{change.item} {when}"})
    return _raw_dropped(decision.model_copy(update={"citations": [], "schedule_change": change}))


def _flight_clue(event: Event, state: TripState) -> Decision | None:
    """여행자 항공편이 바뀔 수도 있다는 대화(전한 말 포함) → 단서. 연쇄 계산은 항공사 메일이 오면 그때 한다.
    문장마다 따로 본다(utterance): 그 문장의 비행기가 누구 것인지("나도 비행기"·"민수는 비행기"는 동행자),
    다른 편명("KE1234편")인지, 소식이 부정됐는지("결항 아니래", "지연 없이")를 그 문장 안에서만 판단한다."""
    flight = _item(state, "flight")
    if flight is None:
        return None
    hit = next((h for part in utterance.sentences(event.text or "") if (h := _flight_news(part.text, flight, state))), None)
    if hit is None:
        return None
    news, quote = hit
    cite = _cite(event, quote)
    if any((r.get("key") or {}).get("after") for r in state.notified):
        # 항공편은 항공사 공지(#12 연쇄 계산)가 우선이다. 이미 받은 뒤의 대화 소식은 조용히 넘긴다
        return _raw_dropped(Decision(decision="silent_duplicate", reason=f"항공편 {news} · 이미 항공사 공지로 받은 변경",
                                     citations=cite))
    seen = changes(state)
    if any(c.get("item_id") == flight.id and c.get("why") == news for c in seen):
        return _raw_dropped(Decision(decision="silent_duplicate", reason=f"항공편 {news} · {SCHEDULE_DUPLICATE}",
                                     citations=cite))
    arrive = getattr(flight, "arrive", None)
    change = ScheduleChange(change="changed", status="clue", item_id=flight.id, item=_flight_name(flight),
                            before=_time(arrive, state) if arrive else None, who=getattr(event, "author", None),
                            why=news, quote=quote)
    seen.append({"event_id": event.event_id, **change.model_dump(mode="json", exclude={"quote"}), "question": FLIGHT_QUESTION})
    return Decision(decision="clue_only_unverified", schedule_change=change, citations=cite,
                    reason=f"항공편 {news} (대화 단서) · {change.item} · 항공사 메일로 확인되면 그때 연쇄 계산, 일정 그대로")


FLIGHT_QUESTION = "항공사에서 바뀐 시각을 메일이나 문자로 받으셨나요? 받으시면 그 메일로 이어지는 일정을 다시 계산해 드릴게요."
_CODE = re.compile(r"(?<![A-Za-z])([A-Z]{2})\s?(\d{3,4})(?!\d)")


def _flight_news(sentence: str, flight, state: TripState) -> tuple[str, str] | None:
    """한 문장이 여행자 항공편 소식이면 (종류, 인용 구간)."""
    if not FLIGHT_TALK.search(sentence) or OWN_FLIGHT.search(sentence):
        return None
    if schedule_change.PAST.search(sentence) and not schedule_change.PAST_AS_REF.search(sentence):
        return None  # "어제 비행기 연착됐었어": 지난 일
    code = (getattr(flight, "flight", None) or "").replace(" ", "")
    if any(m.group(1) + m.group(2) != code for m in _CODE.finditer(sentence)):
        return None  # 다른 편명("KE1234편")은 여행자 항공편이 아니다
    if not _our_flight(sentence, flight, state) and any(_person(m.group(1)) for m in _FLIGHT_OWNER.finditer(sentence)):
        return None  # 다른 멤버의 비행기
    for label, rule in FLIGHT_NEWS.items():
        for m in rule.finditer(sentence):
            if not utterance.negated(sentence, m.start(), m.end()):  # "결항 아니래", "지연 없이 정상"
                return label, m.group(0)
    return None


def _person(word: str) -> bool:
    """'지수 비행기'의 지수처럼 사람으로 볼 말. 장소·때 말과 "그러는데 비행기"처럼 말끝(는데·서·고…)은 아니다."""
    return word not in _NOT_PEOPLE and not re.search(r"(?:는데|데|는|은|면|서|고|게|까|요|도|래|대|니)$", word)


def _our_flight(text: str, flight, state: TripState) -> bool:
    """여행자 항공편이라고 분명한 말: 우리·저희, 편명, 원래 도착 시각("6시 도착 비행기", "18:00")."""
    code = (getattr(flight, "flight", None) or "").replace(" ", "")
    if OURS.search(text) or (code and code in text.replace(" ", "")):
        return True
    arrive = getattr(flight, "arrive", None)
    if not arrive:
        return False
    at = _time(arrive, state)
    hour12 = at.hour % 12 or 12
    exact = "" if at.minute else r"(?!\s*\d)"  # "6시 도착"은 맞고 "6시 30분 도착"은 다른 시각
    clock = rf"(?<!\d)(?:{at:%H:%M}|(?:{hour12}|{at.hour})시(?:\s*{at.minute}분)?{exact})"
    return bool(re.search(clock + r"\s*(?:에\s*)?(?:도착|착륙|내리는)", text))


def _flight_name(flight) -> str:
    code = getattr(flight, "flight", None)
    return f"항공편 {code}" if code else "항공편"


_ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d")
TRIP_MARGIN = timedelta(days=1)  # 첫 일정 전날 ~ 마지막 일정 다음 날(날짜 기준)까지를 여행 기간으로 본다


def trip_span(state: TripState) -> tuple[datetime, datetime] | None:
    """여행 기간: 일정 항목의 시각 중 가장 이른 것 ~ 가장 늦은 것."""
    times = [parse_aware(v) for item in state.items for v in item.model_dump().values()
             if isinstance(v, str) and _ISO.match(v)]
    return (min(times), max(times)) if times else None


def _trip_dates(state: TripState):
    span = trip_span(state)
    if span:
        zone = ZoneInfo(state.tz)
        return tuple(t.astimezone(zone).date() for t in span)


def _outside_trip(change: ScheduleChange, state: TripState) -> bool:
    """새 약속은 기간 밖이면 제외하고 기존 항목 변경은 _schedule에서 단서로 남긴다."""
    if change.change != "new" or not change.after or not (dates := _trip_dates(state)):
        return False
    first, last = dates
    return not first - TRIP_MARGIN <= change.after.astimezone(ZoneInfo(state.tz)).date() <= last + TRIP_MARGIN


def _mentions_flight(text: str, state: TripState) -> bool:
    for item in state.items:
        code = getattr(item, "flight", None)
        if item.type == "flight" and isinstance(code, str) and code.strip() and re.search(
                rf"(?<![A-Z0-9]){re.escape(code.strip())}(?![A-Z0-9])", text, re.IGNORECASE):
            return True
    return False


_OUTSIDE_PLAN = "여행 기간 밖의 별도 계획"
_PAST_DATE = "이미 지난 날짜만 언급해 일정에서 제외"
OUT_OF_TRIP = (_OUTSIDE_PLAN, _PAST_DATE)  # 감지 화면이 "여행 기간 밖이라 건너뜀"으로 세는 결정 이유


def _separate_plan(text: str, sent: datetime, dates: tuple, change: ScheduleChange, state: TripState) -> bool:
    """보낸 날 기준으로 날짜가 분명한 별도 계획만 제외한다. 모델이 추정한 변경 시각만으로 버리지 않는다."""
    if change.change != "changed" or not (schedule_change._STANDALONE_DAY.search(text)
                                          or schedule_change.MONTH_DAY.search(text) or _FULL_DATE.search(text)):
        return False
    if (schedule_change.MOVE.search(text) or schedule_change.CANCEL.search(text) or schedule_change.STAY.search(text)
            or schedule_change.DAY_TO.search(text) or schedule_change.relative_shift(text) is not None
            or re.search(r"기존|원래|예약한|잡아\s*둔|연장|변동", text)
            or change.item in text or _mentions_flight(text, state)):
        return False
    day = schedule_change._day(text, sent, single=True)
    first, last = dates
    return day is not None and not first - TRIP_MARGIN <= day <= last + TRIP_MARGIN


def _trip_check(event: Event, state: TripState, change: ScheduleChange, tier: dict | None) -> str | None:
    """조회 시작일과 별개로, 이 여행에 연결할 근거가 부족한 변경은 단서로만 표시한다."""
    if event.source != "slack" or not (dates := _trip_dates(state)):
        return None
    first, last = dates
    zone = ZoneInfo(state.tz)
    sent = parse_aware(event.occurred_at).astimezone(zone)
    text = event.text or ""
    reply = tier and tier.get("proposal_event_id")
    if not reply and _separate_plan(text, sent, dates, change, state):
        return _OUTSIDE_PLAN
    if change.after and not first - TRIP_MARGIN <= change.after.astimezone(zone).date() <= last + TRIP_MARGIN:
        return "변경 시각이 여행 기간을 벗어나요"
    if sent.date() >= first or reply:
        return None  # 짧은 동의는 이미 확인한 제안에만 연결한다.
    if match := _FULL_DATE.search(text):
        try:
            day = datetime(*map(int, match.groups())).date()
        except ValueError:
            return "여행 날짜를 확인해 주세요"
    else:
        day = schedule_change._day_rules(text, sent)
    if day is not None:
        return None if first <= day <= last else "대화에서 말한 날짜가 여행 기간과 달라요"
    if _mentions_flight(text, state):
        return None
    return "이 여행에 관한 대화인지 확인해 주세요"


REPLY_WINDOW = timedelta(minutes=30)  # 제안·확정 뒤 이 시간 안의 짧은 대답만 그 제안에 대한 말로 본다
REPLY_MAX_LEN = 30
_AGREE = re.compile(r"ㅇㅋ|ㅇㅇ|오키|오케이|(?<![A-Za-z])ok(?![A-Za-z])|(?<![가-힣])콜(?![가-힣])|ㄱㄱ|고고|찬성|"
                    r"좋아|좋다|좋지|좋음|좋네|굿|그래|그러자|그렇게\s*(?:하자|해|ㄱ)|괜찮아|괜찮음|괜찮지|괜춘|상관\s*없|👍", re.IGNORECASE)
_DISAGREE = re.compile(r"싫어|싫은데|싫음|반대|별로|ㄴㄴ|노노|안\s*돼|안\s*되|안\s*될|힘들|어려울|어렵|그건\s*좀|잠깐|"
                       r"못\s*(?:가|해|맞|하)|다시\s*(?:생각|얘기)")


_SHORT_OBJECTION = re.compile(
    r"(?:아|아니|잠깐|난|저는|나는|전|나|저|그건|그거|그때|그날|그시간은?|진짜|너무|좀|절대)*"
    r"(?:싫어|싫은데|싫음|반대|별로|ㄴㄴ|노노|안돼|안되|안될|힘들|어려울|어렵|그건좀|잠깐|못가|못해|못하|다시생각|다시얘기|안좋아)"
    r"(?:해|야|요|이야|예요|인데|는데|어|듯|것같아|거같아|겠어|자|하자|돼|다|네|지|라고|서|지마){0,3}"
)


def close_applied_talk(event: Event, state: TripState) -> None:
    """이미 반영한 합의도 대화의 경계다. 같은 방·스레드에서만 앞 제안으로의 답 연결을 닫는다."""
    if prev := _open_talk(event, state):
        prev.setdefault("closed_replies", []).append(getattr(event, "thread", None))
        prev.setdefault("closed_by", []).append(event.event_id)
        prev.pop("open", None)


def _open_talk(event: Event, state: TripState) -> dict | None:
    """방금(REPLY_WINDOW 안) 나온 제안·확정 감지 한 건. 대답을 이어 읽을 대상."""
    try:
        now = parse_aware(event.occurred_at)
    except (TypeError, ValueError):
        return None
    for rec in reversed(changes(state)):
        if not rec.get("at"):
            continue
        if not timedelta(0) <= now - parse_aware(rec["at"]) <= REPLY_WINDOW:
            return None
        if getattr(event, "thread", None) in rec.get("closed_replies", ()) and _same_talk(event, rec):
            return None
        if rec.get("trip_check") and _same_talk(event, rec):
            # 불명확한 대화 뒤의 맞장구가 그보다 앞선 별도 제안에 붙지 않게 한다.
            return rec if rec["item_id"] and _DISAGREE.search(event.text or "") else None
        if rec["status"] in ("proposed", "confirmed") and rec["item_id"] and _same_talk(event, rec):
            return rec  # 단서(반대 의견·빠짐·못 읽은 말)는 건너뛰고 그 앞의 제안·확정을 본다
    return None


_CMD_HEAD = re.compile(r"렌터카|숙소|호텔|항공|비행기|예약")
_CMD_VERB = re.compile(r"(?:취소|변경|바꾸|바꿔|바꿀|예약|옮기|당기|미루)[가-힣]*$")
_CMD_GAP = re.compile(r"\s*(?:예약)?\s*(?:을|를|은|는|이|가|도)?\s*")


def _command_quote(span: str) -> str:
    """지시 인용은 대상+동사("호텔 취소해")만. 사이에 다른 말이 끼면("호텔 예약자 이름은 김가상인데 취소해")
    그 말에 이름·번호가 섞일 수 있어 동사("취소해")만 남긴다(#141 리뷰)."""
    head, verb = _CMD_HEAD.match(span), _CMD_VERB.search(span)
    if head is None or verb is None:
        return verb.group(0) if verb else ""
    return span if _CMD_GAP.fullmatch(span[head.end():verb.start()]) else verb.group(0)


def _rival(event: Event, state: TripState, rec: dict) -> bool:
    """rec 말고도 같은 대화·같은 항목에 다른 내용의 제안이 아직 열려 있는가(REPLY_WINDOW 안)."""
    now = parse_aware(event.occurred_at)
    return any(c is not rec and c.get("status") == "proposed" and not c.get("settled") and c.get("item_id") == rec["item_id"]
               and (c.get("change"), c.get("after")) != (rec["change"], rec.get("after")) and _same_talk(event, c)
               and c.get("at") and timedelta(0) <= now - parse_aware(c["at"]) <= REPLY_WINDOW
               for c in changes(state))


_OBJECTION = "제안에 반대 의견"
_HOLDOUT = "의 반대가 남아 있음"


def _holdouts(state: TripState, rec: dict, who: str | None) -> list[str]:
    """rec 제안 뒤 같은 대화에서 반대했고, 그 뒤로 스스로 동의하지 않은 사람들(지금 말하는 사람 제외).
    참여자마다 마지막 입장만 본다: 반대 → 동의로 바꾼 사람은 풀린 것으로 친다."""
    seen = changes(state)
    stance: dict[str, str] = {}
    for c in seen[next((i for i, c in enumerate(seen) if c is rec), len(seen)) + 1:]:
        same_talk = c.get("thread") == rec.get("thread") or (c.get("thread") is not None and c.get("thread") == rec.get("root"))
        if (c.get("item_id"), c.get("after")) != (rec["item_id"], rec.get("after")) or not same_talk:
            continue
        if c.get("who") in (None, UNKNOWN_AUTHOR):
            continue  # 누가 말했는지 모르면 사람별로 셀 수 없다
        if c.get("why") == _OBJECTION:
            stance[c["who"]] = "no"
        elif c.get("status") == "confirmed" or str(c.get("why", "")).endswith(_HOLDOUT):
            stance[c["who"]] = "yes"  # 확정했거나, 반대가 남아 확정은 못 했지만 동의한 사람
    return [p for p, s in stance.items() if s == "no" and p != who]


def _talk(event: Event) -> dict:
    """감지 기록에 붙이는 대화 위치: 스레드 답글이면 원글, 원글이면 자기 자신(나중에 달릴 스레드의 원글)."""
    return {"thread": getattr(event, "thread", None), "root": event.source_record_id}


def _same_talk(event: Event, rec: dict) -> bool:
    """대답은 같은 대화의 제안에만 잇는다(#141 리뷰). 스레드 답글 → 그 스레드의 원글과 답글만,
    채널 본문 글 → 채널 본문의 제안만. 스레드가 없는 입력(시나리오·메일)은 모두 채널 본문이다."""
    thread = getattr(event, "thread", None)
    if thread is not None:
        return thread in (rec.get("thread"), rec.get("root"))
    return rec.get("thread") is None


def _last_item(event: Event, state: TripState) -> str | None:
    rec = _open_talk(event, state)
    return rec["item_id"] if rec else None


def _detect_quiet(event: Event, state: TripState) -> ScheduleChange | None:
    seen = changes(state)
    return schedule_change.detect(event, state, agreed=_agreed(state), last=(seen[-1]["item_id"] or "new") if seen else None)


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


_CLOCK = re.compile(r"(?<!\d)\d{1,2}\s*(?:시(?:\s*(?:반|\d{1,2}\s*분))?|:\s*\d{2}(?!\d))|(?<![가-힣])(?:정오|자정)")  # 시각을 말했는지만 본다
_DAY_WORDS = {"오늘": 0, "내일": 1, "모레": 2, "글피": 3}
_DAY = re.compile(r"오늘|내일|모레|글피|(?<!\d)(\d{1,2})\s*일(?!\s*(?:찍|정|단|부|반|행|동안|간))")


def _same_clock(text: str, at: datetime | None, now: datetime | None = None) -> bool:
    """대답에 시각·날짜가 있으면 제안한 것과 같아야 한다("8시 좋아"). 없으면 그대로 받는다("ㅇㅋ").
    "21:00 좋아"·"내일 8시 좋아"처럼 다른 시각·날짜를 말하면 그 제안에 대한 동의가 아니다(#141 리뷰)."""
    said = re.sub(r"(아침|점심)\s*(?=(\d{1,2})\s*시(?!간))",
                  lambda m: "오전 " if m[1] == "아침" or m[2] in ("10", "11") else "오후 ", clock.plain(text))
    clocks = list(re.finditer(rf"(?<!\d){clock.CLOCK}", said))
    days = list(_DAY.finditer(said))
    if not clocks and re.search(r"\d\s*시간", said):
        return False  # "3시간 뒤 좋아"
    if not clocks and not days:
        return True
    if at is None:
        return False
    if clocks:
        if not clock.fits(clocks[-1], at):  # "오전 9시 좋아"·"21시 좋아"는 다른 쪽 9시 제안에 대한 동의가 아니다
            return False
        hour, minute = clock.hour24(clocks[-1])
        at -= timedelta(days=hour // 24, minutes=min(minute, 0))  # "오늘 밤 12시"·"내일 0시 10분 전"이 말한 날짜로
    if days and now is not None:
        word = days[-1]
        if word.group(1):
            if int(word.group(1)) != at.day:
                return False
        elif (at.date() - now.astimezone(at.tzinfo).date()).days != _DAY_WORDS[word.group(0)]:
            return False
    return True


def _reply(event: Event, state: TripState) -> Decision | None:
    """방금 나온 제안·확정에 대한 대답을 이어 읽는다(#119).
    - 제안 뒤 다른 사람의 동의("ㅇㅋ", "좋아", "8시 괜찮아") → 확정
    - 제안·확정 뒤 반대("난 반대", "안 될 듯", "잠깐") → 단서(일정 그대로, 사람이 확인)
    - 확정 뒤 "원래대로 하자" → 원래 시각으로 되돌리는 확정
    제 변화를 말하는 대답("그래 9시로 하자")은 여기서 읽지 않고 보통 감지로 넘긴다. 열린 제안이 없으면 None(지금처럼 버림)."""
    text = (getattr(event, "text", None) or "").strip()
    rec = _open_talk(event, state)
    if rec is None or not text or len(text) > REPLY_MAX_LEN:
        return None
    if schedule_change.sit_out(event, state, rec["item_id"]):
        return None  # "난 빠질게"는 반대가 아니라 그 사람만 빠짐
    after = parse_aware(rec["after"]) if rec.get("after") else None
    before = parse_aware(rec["before"]) if rec.get("before") else None
    base = {k: rec.get(k) for k in ("change", "item_id", "item")} | {"before": before, "after": after}
    who = getattr(event, "author", None)

    def agree(agreement_quote: str) -> Decision:
        holdouts = _holdouts(state, rec, who)
        untimed = rec.get("tier") == "local" and rec.get("after") is None and rec.get("change") != "cancelled"
        if holdouts or untimed:
            # A 제안 → B 반대 → C 동의: B의 반대가 풀리지 않았으니 확정하지 않고 사람에게 다시 묻는다
            # 로컬 모델이 읽은 시각 없는 제안에 대한 동의: 언제로 바꾸는지 모르니 확정하지 않는다
            label = f"{', '.join(holdouts)}{_HOLDOUT}" if holdouts else UNTIMED_AGREEMENT
            changes(state).append({"event_id": event.event_id, **base | {"before": rec.get("before"), "after": rec.get("after")},
                                   "status": "clue", "who": who, "why": label, "at": str(event.occurred_at), **_talk(event)})
            shown = ScheduleChange(**base, status="clue", who=who, why=label, quote=agreement_quote)
            return Decision(decision="clue_only_unverified", citations=_cite(event, agreement_quote), schedule_change=shown,
                            reason=f"{rec['item']} · {label} · 일정 그대로, 사람이 확인")
        agreed = ScheduleChange(**base, status="confirmed", who=who, why=rec.get("why"), quote=agreement_quote)
        # 로컬 모델이 읽은 제안에 대한 동의: 확정은 사람이 했지만 항목·시각은 로컬 모델이 읽은 값이다
        tier = {"tier": "local", "rule_status": "confirmed"} if rec.get("tier") == "local" else {"tier": "rule"}
        # 짧은 동의는 제안과 별도 행이다. 승인할 때 그 제안 원문도 함께 확인한다.
        tier["proposal_event_id"] = rec["event_id"]
        return _schedule(event, state, agreed, _cite(event, agreed.quote), tier)

    asked: list[str | None] = []
    pointed: list[bool] = []  # Gemma가 짚은 대답 줄이 이 제안(또는 그에 대한 동의)인가

    def gemma() -> str | None:
        """이 말이 열린 제안에 동의·반대·상관없음인지 Gemma가 앞 대화 원문과 함께 읽는다(한 메시지에 한 번).
        꺼져 있으면 "off"(규칙만), 답을 못 받으면 None."""
        if not asked:
            if not (event.source == "slack" and local_slack.enabled()):
                asked.append("off")
            else:
                rows = _recent_rows(event, state)
                got = local_slack.stance(text, who, _proposal(rec), [line for line, _ in rows], parse_aware(event.occurred_at))
                to = rows[got[1] - 1][1] if got and got[1] and 0 < got[1] <= len(rows) else None
                ours = {rec["event_id"]} | {c.get("event_id") for c in changes(state)
                                            if (c.get("item_id"), c.get("after")) == (rec["item_id"], rec.get("after"))}
                pointed.append(to is not None and to in ours)
                if got is None:
                    asked.append(None)
                elif to is not None and to not in ours:
                    # 다른 줄에 단 대답: "협재 해변?" 뒤의 "좋아", "아르떼뮤지엄 가자" 뒤의 "최악이다"는 숙소 이야기가 아니다
                    asked.append("unrelated")
                elif got[0] == "agree" and to is None:
                    asked.append(None)  # 동의인데 무엇에 대한 대답인지 못 짚으면 확정하지 않는다(규칙 결과를 단서로)
                else:
                    asked.append(got[0])
        return asked[0]

    def clue(label: str, quote: str) -> Decision:
        changes(state).append({"event_id": event.event_id, **base | {"before": rec.get("before"), "after": rec.get("after")},
                               "status": "clue", "who": who, "why": label, "at": str(event.occurred_at), **_talk(event)})
        shown = ScheduleChange(**base, status="clue", who=who, why=label, quote=quote)
        return Decision(decision="clue_only_unverified", citations=_cite(event, quote), schedule_change=shown,
                        reason=f"{rec['item']} · {label} · 일정 그대로, 사람이 확인")

    # 확정 직후의 짧은 번복은 새 취소 요청으로 실행하지 않고 원래 카드의 승인을 막는다.
    if (event.source == "slack" and rec["status"] == "confirmed"
            and re.fullmatch(r"(?:아니[\s,]*)?(?:취소하자|취소할게|철회할게|취소해줘)[.!~\s]*", text)):
        return clue("확정 뒤 반대 의견", text)
    own = _detect_quiet(event, state)
    if own is not None and own.status != "clue":
        # "그래 9시로 하자": 다른 사람이 같은 제안을 되풀이 → 동의로 확정. 다른 변화를 말하면 보통 감지로 넘긴다
        if not (rec["status"] == "proposed" and who is not None and who != rec.get("who")
                and (own.change, own.item_id, own.after) == (rec["change"], rec["item_id"], after)):
            return None
        return agree(own.quote)
    if rec["status"] == "proposed" and _gave_up(text):
        # "취소할까 했는데 그냥 가자", "취소 안 해도 돼", "안 미뤄도 돼": 제안을 단념 → 닫고 일정 그대로
        quote = next(m.group(0) for p in (GIVE_UP, schedule_change.CANCEL_NEGATED, schedule_change.NEG_MOVE)
                     if (m := p.search(text)))
        label = "제안을 거둠" if who is not None and who == rec.get("who") else GAVE_UP  # 제안한 사람 자신이면 거둠
        changes(state).append({"event_id": event.event_id, **base | {"before": rec.get("before"), "after": rec.get("after")},
                               "status": "clue", "who": who, "why": label, "at": str(event.occurred_at), **_talk(event)})
        shown = ScheduleChange(**base, status="clue", who=who, why=label, quote=quote)
        return Decision(decision="clue_only_unverified", citations=_cite(event, quote), schedule_change=shown,
                        reason=f"{rec['item']} · {label}")
    if rec["status"] == "confirmed" and schedule_change.STAY.search(text) and before is not None:
        back = ScheduleChange(**base | {"before": after, "after": before}, status="proposed", who=who,
                              why="앞서 정한 변경을 되돌림", quote=schedule_change.STAY.search(text).group(0))
        return _schedule(event, state, back, _cite(event, back.quote))
    if not _same_clock(text, after if rec["change"] != "cancelled" else None, parse_aware(event.occurred_at)) and rec["change"] != "cancelled":
        other = _CLOCK.search(schedule_change._digits(text)) or _DAY.search(schedule_change._digits(text))
        if rec["status"] != "proposed" or not _AGREE.search(text) or other is None or other.group(0) not in text:
            return None
        # "8시 어때?" → "21:00 좋아": 다른 시각을 말한 대답. 제안을 확정하지 않고 사람이 확인할 단서로 남긴다
        label = "제안과 다른 시각을 말함"
        changes(state).append({"event_id": event.event_id, **base | {"before": rec.get("before"), "after": rec.get("after")},
                               "status": "clue", "who": who, "why": label, "at": str(event.occurred_at), **_talk(event)})
        shown = ScheduleChange(**base, status="clue", who=who, why=label, quote=other.group(0))
        return Decision(decision="clue_only_unverified", citations=_cite(event, other.group(0)), schedule_change=shown,
                        reason=f"{rec['item']} · {label} · 일정 그대로, 사람이 확인")
    yes_words = list(_AGREE.finditer(text))
    stay = schedule_change.STAY.search(text) if rec["status"] == "proposed" else None  # 제안 뒤 "원래대로 하자"
    if no := (_DISAGREE.search(text) or stay
              or next((m for m in yes_words if utterance.negated(text, m.start(), m.end())), None)):
        # 다른 화제의 부정 표현만으로 앞 제안에 반대했다고 판단하지 않는다. 켜져 있으면 Gemma가 앞 대화를 보고 가린다
        g = gemma() if not stay else "off"
        if g == "unrelated":
            return None
        if g == "agree":
            return clue(local_slack.DIFFERENT, no.group(0))
        if g in ("off", None) and event.source == "slack" and not stay and not _SHORT_OBJECTION.fullmatch(
            re.sub(r"[\s.!?~ㅋㅎㅠㅜ,]", "", text)
        ):
            item = next((i for i in state.items if i.id == rec["item_id"]), None)
            topic = schedule_change.REFERS.get(item.type) if item else None
            if not (_CLOCK.search(text) or (topic and topic.search(text))):
                return None
        quote = text[max(0, no.start() - 2):no.end()].strip() if no in yes_words else no.group(0)  # "난 반대", "안 좋아"
    else:
        yes = yes_words[0] if yes_words else None
        mine = who is not None and who == rec.get("who")
        if yes is None:
            # 동의·반대 낱말이 없는 짧은 말("너가 돈 다 낼거야?", "그럼 그걸로"): Gemma가 읽은 입장은 단서까지만 남긴다
            g = gemma() if not mine else "off"
            if not (pointed and pointed[0]):
                return None  # 낱말 단서가 없으면 Gemma가 그 제안에 단 대답이라고 짚었을 때만 단서로 남긴다("최악이다", "대답")
            if g == "agree" and rec["status"] == "proposed":
                return clue(GEMMA_AGREED, text.strip()[:REPLY_MAX_LEN])
            if g == "disagree":
                return clue("확정 뒤 반대 의견" if rec["status"] == "confirmed" else _OBJECTION, text.strip()[:REPLY_MAX_LEN])
            return None
        if rec["status"] == "confirmed" or mine:
            return None  # 이미 확정된 것에 대한 맞장구, 제안한 사람 자신의 "ㅇㅋ"는 새 결정이 아니다
        g = gemma()
        if g == "off" and event.source == "slack" and not _addressed(text, yes, rec, state):
            return None  # "오늘 날씨 좋다"의 "좋다"는 날씨 이야기다: 제안에 대한 동의로 읽지 않는다
        if g == "unrelated":
            return None  # 켜져 있으면 무엇에 대한 동의인지 Gemma가 앞 대화를 보고 가린다("그래 바다앞 가게 찾아보자")
        if g == "disagree":
            return clue(local_slack.DIFFERENT, yes.group(0))
        if g is None:
            if not _addressed(text, yes, rec, state):
                return None
            return clue(GEMMA_MISSING, yes.group(0))  # Gemma가 켜져 있는데 답이 없으면 규칙만으로 확정하지 않는다
        if _rival(event, state, rec) and not (_CLOCK.search(schedule_change._digits(text))):
            # 같은 대화에 같은 항목의 다른 제안이 함께 열려 있고 "ㅇㅋ"만 왔다 → 어느 쪽 동의인지 몰라 확정하지 않는다
            label = "어느 제안에 동의했는지 모름"
            changes(state).append({"event_id": event.event_id, **base | {"before": rec.get("before"), "after": rec.get("after")},
                                   "status": "clue", "who": who, "why": label, "at": str(event.occurred_at), **_talk(event)})
            shown = ScheduleChange(**base, status="clue", who=who, why=label, quote=yes.group(0))
            return Decision(decision="clue_only_unverified", citations=_cite(event, yes.group(0)), schedule_change=shown,
                            reason=f"{rec['item']} · {label} · 일정 그대로, 사람이 확인")
        return agree(yes.group(0))
    label = ("확정 뒤 반대 의견" if rec["status"] == "confirmed"
             else "제안을 거둠" if who is not None and who == rec.get("who") else _OBJECTION)
    changes(state).append({"event_id": event.event_id, **base | {"before": rec.get("before"), "after": rec.get("after")},
                           "status": "clue", "who": who, "why": label, "at": str(event.occurred_at), **_talk(event)})
    shown = ScheduleChange(**base, status="clue", who=who, why=label, quote=quote)
    return Decision(decision="clue_only_unverified", citations=_cite(event, quote), schedule_change=shown,
                    reason=f"{rec['item']} · {label} · 일정 그대로, 사람이 확인")



_SHORT_AGREE = re.compile(
    r"(?:응|어|오|아|웅|엉|네|넹|예|음|그럼|난|나|나도|나는|저도|저는|전|우리|다들|완전|진짜|너무|넘|엄청|다|"
    r"그거|그게|그것도|그렇게|ㅇㅇ|ㅇㅋ|ok|콜)*"
    r"(?:ㅇㅋ|ㅇㅇ|오키|오케이|ok|콜|ㄱㄱ|고고|찬성|좋아|좋다|좋지|좋음|좋네|굿|그래|그러자|그렇게하자|그렇게해|그렇게ㄱ|"
    r"괜찮아|괜찮음|괜찮지|괜춘|상관없|👍)"
    r"(?:요|용|염|어|음|지|네|다|함|해|하자|ㅇ|ㅇㅇ|ㅇㅋ|좋아|그래|굿|콜|ㄱㄱ|👍){0,3}",
    re.IGNORECASE)
_AGREE_LEAD = re.compile(r"(?:응|어|오|아|웅|엉|네|넹|예|음|그럼|난|나도|저도)?$")


def _addressed(text: str, yes: re.Match, rec: dict, state: TripState) -> bool:
    """동의 낱말이 방금 제안을 향한 말인가. 짧은 동의만 있는 말("ㅇㅋ", "나도 좋아"), 동의 낱말로 시작하는 말
    ("ㅇㅇ 근데 피곤해"), 제안의 시각이나 그 일정을 가리키는 말이 함께 있는 말("8시 괜찮아", "약속 좋다")만 동의로 본다.
    "오늘 날씨 좋다"처럼 다른 대상을 두고 한 "좋다"는 동의가 아니다(반대 쪽 _SHORT_OBJECTION과 같은 기준)."""
    if _SHORT_AGREE.fullmatch(re.sub(r"[\s.!?~ㅋㅎㅠㅜ,^]", "", text)):
        return True
    item = next((i for i in state.items if i.id == rec["item_id"]), None)
    topic = schedule_change.REFERS.get(item.type) if item else None
    if _AGREE_LEAD.match(re.sub(r"[\s.!?~ㅋㅎㅠㅜ,^]", "", text[:yes.start()])):
        # "그래 바다앞 가게 찾아보자": 동의 낱말 뒤에 다른 것을 하자는 새 제안이 이어지면 앞 제안에 대한 동의가 아니다
        # (12/21 테스트방: 숙소 제안을 "싫어"한 사람의 이 말을 숙소 확정으로 읽음). 제안 일정·시각을 함께 말하면 동의다
        rest = text[yes.end():]
        if not (CHANGE_TALK.search(rest) and not _CLOCK.search(schedule_change._digits(rest))
                and not (topic and topic.search(rest))):
            return True
    return bool(_CLOCK.search(schedule_change._digits(text)) or (topic and topic.search(text)))  # "오늘"만으로는 제안을 가리키지 않는다

def _detect(event: Event, state: TripState) -> ScheduleChange | None:
    seen = changes(state)
    last = (seen[-1]["item_id"] or "new") if seen else None
    change = schedule_change.detect(event, state, agreed=_agreed(state), last=last)
    return change and change.model_copy(update={"why": schedule_change.why(_until_change(event.text or "", change.quote))})


def _until_change(text: str, quote: str) -> str:
    """사유는 변경을 말한 문장까지에서만 찾는다: "8시로 하자. 내일은 비 온대"의 비는 이유가 아니다."""
    at = text.find(quote) if quote else -1
    if at < 0:
        return text
    end = next((p.start + len(p.text) for p in utterance.sentences(text) if p.start + len(p.text) > at), len(text))
    return text[:end]


# 아파서 바뀐 일정 뒤에 오는 "다 나았어"·"몸 괜찮아졌어"는 일정이 되돌아갈 수 있다는 단서(#119)
RECOVERED = schedule_change.RECOVERED


def _recovered(event: Event, state: TripState) -> Decision | None:
    """바로 앞까지 '아파서' 바뀐 일정이 그대로이고, 아팠던 그 사람이 나았다고 하면 단서로 남긴다.
    시각은 정하지 않고 사람이 확인한다. 누가 말했는지 모르면(이름표 없음) 다른 사람의 말일 수 있어 남기지 않는다."""
    text = event.text or ""
    hit = RECOVERED.search(text)
    if hit is None or any(w in text for w in EMOTION_WORDS):
        return None
    who = getattr(event, "author", None)
    sick = next((c for c in reversed(changes(state)) if c.get("why") == "아파서" and c.get("item_id")), None)
    if sick is None or next(c for c in reversed(changes(state)) if c.get("item_id") == sick["item_id"]) is not sick:
        return None  # 그 뒤에 이미 다른 변화(나았다는 단서 포함)가 있으면 다시 알리지 않는다
    if who in (None, UNKNOWN_AUTHOR) or sick.get("who") != who:
        return None
    before = datetime.fromisoformat(sick["before"]) if sick.get("before") else None
    change = ScheduleChange(change="changed", status="clue", item_id=sick["item_id"], item=sick["item"],
                            before=before, who=who, why="나아져서", quote=hit.group(0))
    return _schedule(event, state, change, _cite(event, hit.group(0)))


UNKNOWN_AUTHOR = "동행자"  # 슬랙 어댑터가 사용자를 모를 때 쓰는 이름표


SCHEDULE_DUPLICATE = "이미 감지한 일정 변화"
GEMMA_AGREED = "로컬 모델이 동의로 읽음 · 사람이 확인"
GEMMA_MISSING = "로컬 모델이 동의를 확인하지 못함 · 사람이 확인"


def _proposal(rec: dict) -> str:
    """Gemma에게 보여 줄 열린 제안 한 줄: "동행자A가 제안: 친구와 저녁 약속 19:00 → 21:00"."""
    def clock(v):
        return parse_aware(v).strftime("%m-%d %H:%M") if v else "?"
    what = "취소" if rec.get("change") == "cancelled" else f"{clock(rec.get('before'))} → {clock(rec.get('after'))}"
    kind = "제안" if rec["status"] == "proposed" else "확정"
    return f"{rec.get('who') or '누군가'}가 {kind}: {rec.get('item') or '일정'} {what}"


UNTIMED_AGREEMENT = "시각 없는 제안에 동의 · 언제로 바꾸는지 확인 필요"
_DROPPED: dict[int, weakref.ref] = {}  # 원문을 지울 결정(인용 문구로 표시하지 않고 결정 객체 자체로 기억)


def _second_look(event: Event, state: TripState) -> Decision | None:
    """규칙이 잡담으로 버리려는 말을 로컬 모델이 한 번 더 본다(켜져 있을 때만). 찾으면 제안 또는 사람 확인 단서.
    우리 일정을 가리키는 말·시각이 없는 잡담은 보내지 않는다(12/20 시험지 100문장: 이 경로 호출 29 → 18, 놓친 판정 0)."""
    if not local_slack.mentions_item(event.text or "", state):
        return None
    change = local_slack.review(event, state, None, recent(event, state), _agreed(state))
    if change is None and (quote := local_slack.flagged(event)):
        return _raw_dropped(Decision(decision="clue_only_unverified", reason="확인되지 않은 일정 단서 · 로컬 모델이 읽음 · 알림·변경 없음",
                                     citations=_cite(event, quote)), event.source == "slack")
    if change is None or _outside_trip(change, state):
        return None
    return _schedule(event, state, change, _cite(event, change.quote), local_slack.tier(None, change))


def _raw_dropped(decision: Decision, drop: bool = True) -> Decision:
    """이 결정의 원문은 기록에 남기지 않는다(슬랙 대화는 인용한 짧은 구간만 남긴다, #119)."""
    if drop:
        key = id(decision)
        _DROPPED[key] = weakref.ref(decision, lambda _r, k=key: _DROPPED.pop(k, None))
    return decision


def _cite(event: Event, quote: str | None) -> list[Citation]:
    """원문에 실제로 있는 짧은 구간만 인용한다. 맞출 수 없으면 인용 없이(원문에 없는 글을 근거로 대지 않는다)."""
    quote = utterance.quote_in(event.text or "", quote)
    return [Citation(source_record_id=event.source_record_id, quote=quote)] if quote else []


def ignored(decision: Decision) -> bool:
    """원문을 기록에 남기면 안 되는 결정인지. 실행기가 .state.json에서 원문을 지울 때 쓴다.
    일정 변화로 감지한 메시지와 슬랙 대화의 결정은 원문 대신 감지 결과와 짧은 인용만 남긴다(#119)."""
    ref = _DROPPED.get(id(decision))
    return (decision.decision in ("ignore_private", "ignore_sensitive") or decision.schedule_change is not None
            or (decision.decision == "silent_duplicate" and SCHEDULE_DUPLICATE in decision.reason)
            or (ref is not None and ref() is decision))


def extract(event: Event, state: TripState) -> dict[str, Any] | None:
    """{who, fact, eta, place}. 지연 시간도 아는 장소도 없으면 None."""
    text = getattr(event, "text", None) or ""
    delay = DELAY.search(text)
    place = next((p for p in _places() if any(a in text for a in p["aliases"])), None)
    if delay is None and place is None:
        return None
    eta = None
    if delay:
        minutes = int(delay.group(1))
        vehicle = next((v for v in VEHICLES if v in text), "이동")
        appointment = _item(state, "appointment")
        if appointment is not None:
            eta = _time(appointment.at, state) + timedelta(minutes=minutes)
    return {
        "who": getattr(event, "author", None),
        "fact": f"{vehicle} {minutes}분 지연" if delay else "약속 장소 안내",
        "eta": eta,
        "place": place["id"] if place else None,
    }


def _plan(event: Event, state: TripState, fact: dict, cite: list[Citation]) -> Decision:
    place = next((p for p in _places() if p["id"] == fact["place"]), None)
    appointment, hotel = _item(state, "appointment"), _item(state, "hotel")
    exit_at = _airport_exit(state)
    head = f"{fact['who']}: {fact['fact']}" + (f", {_hm(fact['eta'])} 도착 예상" if fact["eta"] else "")
    if not (place and appointment and exit_at and fact["eta"]):
        return Decision(decision="extract_fact", reason=f"{head} · 장소나 도착 시각을 몰라 약속 조정 계산 보류",
                        citations=cite)

    arrive = exit_at + timedelta(minutes=place["taxi_from_airport_min"])
    meet = _ceil10(max(arrive, fact["eta"]))
    duration = getattr(appointment, "duration_min", 60)
    to_hotel = meet + timedelta(minutes=duration + place["to_hotel_min"])
    steps = [
        f"{_hm(exit_at)} 공항 출발 + 택시 {place['taxi_from_airport_min']}분 = {_hm(arrive)} {place['name']}",
        f"동행자 {_hm(fact['eta'])} → {_hm(meet)} 약속 제안",
        f"저녁 {_hm(meet)}~{_hm(meet + timedelta(minutes=duration))} + 숙소 {place['to_hotel_min']}분 = {_hm(to_hotel)} 숙소 도착",
    ]
    new_times = {"companion_eta": fact["eta"], "arrive_place": arrive, "meet": meet, "hotel_arrival": to_hotel}
    reason = f"{head} · 약속 {_hm(meet)} 조정 제안"
    drafts = [Draft(kind="late_notice", citations=cite,
                    text=f"{fact['who']}님, 저는 {_hm(arrive)}쯤 {place['name']}에 도착해요. {_hm(meet)}에 만나는 걸로 할까요?")]
    if hotel is not None:
        until = _time(hotel.checkin_until, state)
        margin = int((until - to_hotel).total_seconds() // 60)
        steps.append(f"{_hm(to_hotel)} < {_hm(until)} 체크인 마감 (여유 {margin}분)" if margin >= 0
                     else f"{_hm(to_hotel)} > {_hm(until)} 체크인 마감 ({-margin}분 초과)")
        if margin < BUFFER_MIN:
            cut = to_hotel - timedelta(minutes=MEAL_CUT_MIN)
            reason += (f" · 경고: 숙소 도착 {_hm(to_hotel)}, 마감까지 {margin}분 여유"
                       f" (식사 {duration - MEAL_CUT_MIN}분 → {_hm(cut)} 도착)")
            drafts.append(Draft(kind="hotel_notice", citations=cite, text=(
                f"{hotel.name} 담당자님, 오늘 체크인이 {_hm(to_hotel)}쯤 될 것 같습니다. "
                f"{_hm(until)} 마감 전 도착 예정이며, 늦어지면 다시 연락드리겠습니다.")))
    return Decision(decision="extract_fact", reason=reason, citations=cite, drafts=drafts,
                    impact=Impact(at_risk=[], calc_steps=steps, new_times=new_times))


STATUS_RANK = {"clue": 0, "proposed": 1, "confirmed": 2}
CHANGE_LABEL = {"new": "새 일정", "changed": "일정 변경", "cancelled": "일정 취소"}


def changes(state: TripState) -> list[dict]:
    """감지한 일정 변화 목록(원문 제외). #33 확인 카드가 읽는다. AI 입력(state.model_dump)에는 나오지 않는다."""
    return state._channel_changes


def _agreed(state: TripState) -> dict[str, datetime | None]:
    """항목별로 가장 최근에 확정된 결과(아직 반영 전): 바뀐 시각, 취소면 None."""
    out = {}
    for c in changes(state):
        if c["item_id"] and c["status"] == "confirmed":
            if c["change"] == "cancelled":
                out[c["item_id"]] = None
            elif c["change"] == "changed" and c["after"]:
                out[c["item_id"]] = datetime.fromisoformat(c["after"])
    return out


def _schedule(event: Event, state: TripState, change: ScheduleChange, cite: list[Citation],
              tier: dict | None = None) -> Decision:
    """감지만 기록한다. 일정 반영은 #33 확인 카드(edit_item·add_item)가 changes(state)를 읽어 처리한다.
    tier: 어느 단계가 판단했는지(local_slack.tier). 없으면 규칙."""
    # 판정 후에도 시각을 못 정한 단서가 명시적으로 지난 날짜만 가리키면 다음 해의 예약에 붙이지 않는다.
    if event.source == "slack" and change.status == "clue" and change.after is None:
        dates = _FULL_DATE.findall(event.text or "")
        if dates:
            sent = parse_aware(event.occurred_at).astimezone(ZoneInfo(state.tz)).date()
            if all(tuple(map(int, parts)) < (sent.year, sent.month, sent.day) for parts in dates):
                state.ignored_log.append({"event_id": event.event_id, "reason": "past_date"})
                return _raw_dropped(Decision(decision="silent_no_impact", reason=_PAST_DATE))
    check = _trip_check(event, state, change, tier)
    if check == _OUTSIDE_PLAN:
        state.ignored_log.append({"event_id": event.event_id, "reason": "outside_trip"})
        # 별도 계획 뒤의 짧은 동의를 이전 제안에 붙이지 않는다. 원글의 개별 스레드는 독립적이다.
        if prev := _open_talk(event, state):
            prev.setdefault("closed_replies", []).append(getattr(event, "thread", None))
        return _raw_dropped(Decision(decision="silent_no_impact", reason=check))
    if check:
        change = change.model_copy(update={"status": "clue"})
    seen = changes(state)
    after = change.after.isoformat() if change.after else None
    rank = STATUS_RANK[change.status]
    rel = schedule_change.relative_shift(event.text or "")
    place = schedule_change.place_key(event.text or "") if change.change == "new" else None

    def duplicate(prev):
        return Decision(decision="silent_duplicate", reason=f"{prev['event_id']}로 {SCHEDULE_DUPLICATE}")

    if prev := next((c for c in seen if c["event_id"] == event.event_id), None):
        return duplicate(prev)  # 같은 메시지를 다시 읽음(커서 저장 전에 멈춘 뒤 다시 실행 등)
    if rel is not None and change.item_id:  # "30분 더 늦게" 맞장구: 바로 앞 감지가 같은 이동이면 반복
        last = next((c for c in reversed(seen) if c["item_id"] == change.item_id), None)
        if (last is not None and last.get("trip_check") == check and last.get("rel") == rel
                and STATUS_RANK[last["status"]] >= rank):
            return duplicate(last)
    # 같은 변화 반복만 1건으로: 시각을 못 읽은 단서·대상을 모르는 단서는 서로 같은지 알 수 없어 합치지 않는다
    if (after is not None or change.change == "cancelled") and (change.item_id or change.change == "new"):
        if change.change == "new":  # 새 일정은 같은 시각에 같은 장소(또는 한쪽이 장소를 말하지 않음)면 같은 일정
            prev = next((c for c in reversed(seen) if c["change"] == "new" and c["after"] == after
                         and STATUS_RANK[c["status"]] >= rank
                         and (c.get("place") == place or None in (c.get("place"), place))), None)
        else:
            # 같은 항목에서 이 결과 이상으로 확실했던 가장 최근 감지와 비교:
            # 8시 → 9시 → 다시 8시(확정)면 새 변화, 9시 확정 → 9시 반 제안 → "그래 9시로 하자"는 반복
            prev = next((c for c in reversed(seen) if c["item_id"] == change.item_id
                         and STATUS_RANK[c["status"]] >= rank), None)
            if prev is not None and (prev["change"], prev["after"]) != (change.change, after):
                prev = None
        if prev is not None and prev.get("trip_check") == check:
            return duplicate(prev)
    waits = change.status == "proposed" and schedule_change.suggestion(event.text or "")
    record = {"event_id": event.event_id, "at": str(event.occurred_at), **_talk(event), **change.model_dump(mode="json", exclude={"quote"}),
              **({"rel": rel} if rel is not None else {}), **({"place": place} if place else {}),
              **({"open": True} if waits else {}), **(tier or {"tier": "rule"}),
              # 감지 때의 앱 일정 버전: 합의 뒤 앱에서 따로 바꿨는지 Conflict Resolver(#209)가 본다
              **({"revision": found.revision} if (found := next((i for i in state.items if i.id == change.item_id), None))
                 else {}),
              **({"trip_check": check} if check else {})}
    if not check and tier and tier.get("tier") == "local":
        record.update(local_slack.asking(event))  # 여행이 불명확하면 시각 선택만으로 확정할 수 없다.
    seen.append(record)
    if check:
        return Decision(decision="clue_only_unverified", citations=cite, schedule_change=change,
                        reason=f"{change.item} · {check} · 단서만 표시, 일정 그대로")

    when = " → ".join(_hm_day(t) for t in (change.before, change.after) if t) or "시각 미상"
    if change.why == schedule_change.SIT_OUT:
        return Decision(decision="clue_only_unverified", citations=cite, schedule_change=change,
                        reason=f"{change.item} · {schedule_change.SIT_OUT} · 모두의 일정은 그대로, 빠지는 사람만 알림")
    if change.why == schedule_change.UNREAD:
        return Decision(decision="clue_only_unverified", citations=cite, schedule_change=change,
                        reason=f"{change.item}에 대한 시간 이야기 · {schedule_change.UNREAD}(규칙이 못 읽음) · 알림만, 일정 그대로")
    head = f"{CHANGE_LABEL.get(change.change, '일정')} 감지 · {change.item} {when}" + _why(change)
    if (shown := local_slack.note(record)) and shown not in head:  # 로컬 모델이 바꾸거나 새로 읽은 판단
        head += f" · {shown}"
    if change.status == "confirmed":
        return Decision(decision="change_confirmed", citations=cite, schedule_change=change,
                        reason=f"{head} (확정) · 반영은 '이렇게 바꿀까요?' 확인 카드를 거쳐서만")
    if change.status == "proposed":
        return Decision(decision="change_proposed", citations=cite, schedule_change=change,
                        reason=f"{head} (제안) · 알림만, 일정 그대로")
    return Decision(decision="clue_only_unverified", citations=cite, schedule_change=change,
                    reason=f"{head} (단서) · 시각을 확정할 수 없어 알림만, 일정 그대로")


def _why(change: ScheduleChange) -> str:
    """사유 표시. 누구 때문인지는 기록(who)에만 두고 알림 문구에는 드러내지 않는다."""
    return f" · {change.why}" if change.why else ""


def _hm_day(t: datetime) -> str:
    return f"{t:%m/%d %H:%M}"


def _ignore(event: Event, state: TripState, decision: str, reason: str) -> Decision:
    state.ignored_log.append({"event_id": event.event_id, "reason": reason})
    label = "민감 정보" if reason == "sensitive" else "개인 대화"
    return Decision(decision=decision, reason=f"{label} · 무시 {len(state.ignored_log)}건 · 원문 저장·AI 전달 안 함")


def _airport_exit(state: TripState) -> datetime | None:
    """가장 최근에 받은 항공편 변경 기준의 공항 출발 시각. 계산은 #5 calc를 그대로 쓴다."""
    latest = next((r for r in reversed(state.notified) if (r.get("key") or {}).get("after")), None)
    if latest is None:
        return None
    key = latest["key"]
    number = key.get("flight")
    if not number:  # 편명 없는 이전 기록은 유효한 예약이 하나일 때만 사용한다.
        flights = [i for i in state.items if i.type == "flight" and i.status != "cancelled"]
        if len(flights) != 1:
            return None
        number = flights[0].flight
    probe = Event(event_id="probe", source="email", source_record_id="probe", trip_id=key.get("trip_id", state.trip_id),
                  type="flight_arrival_changed", flight=number, before=key.get("before"), after=key["after"],
                  occurred_at=latest["occurred_at"])
    exit_at = calc.propagate_delay(state, probe).new_times.get("airport_exit")
    return exit_at.astimezone(ZoneInfo(state.tz)) if exit_at else None


def _places() -> list[dict]:
    return json.loads((DATA / "places.json").read_text(encoding="utf-8"))["places"]


def _item(state: TripState, kind: str):
    return next((i for i in state.items if i.type == kind), None)


def _time(value, state: TripState) -> datetime:
    t = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return t.astimezone(ZoneInfo(state.tz))


def _ceil10(t: datetime) -> datetime:
    base = t.replace(second=0, microsecond=0)
    return base + timedelta(minutes=(math.ceil(base.minute / 10) * 10) - base.minute)


def _hm(t: datetime) -> str:
    return f"{t:%H:%M}"
