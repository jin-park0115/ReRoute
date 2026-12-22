"""Slack에서 찾은 일정 이야기를 루티가 자연스러운 말로 알리고, 사용자가 고를 거리를 준다.

판정은 이미 코드가 끝냈다(channel_filter·slack_evidence). 여기서는 그 판정을 사람 말로 옮길 뿐 판정을 바꾸지 않는다.
- 문장은 이 컴퓨터의 Gemma가 판정 당시의 앞 대화(channel_filter.context, 메모리에만)를 보고 쓴다. 원문은 밖으로 나가지 않는다.
- Gemma가 꺼져 있거나 늦거나, 쓴 문장이 판정에 없는 시각·사람을 말하거나 "바꿨어요"처럼 반영했다고 하면 틀 문장을 쓴다.
- 화면을 다시 그릴 때마다 모델을 부르지 않는다: 같은 판정이면 한 번 쓴 문장을 다시 쓴다. 처음에는 틀 문장, 다음 조회부터 Gemma 문장.
- 고르기: "HH:MM로 바꾸기"·"취소하기"를 고르면 사용자가 정한 것이므로 확인 카드가 뜬다(승인해야 반영). "그대로 두기"는 알림만 접는다.
"""

import re
import threading
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel

from reroute.gates import channel_filter, local_slack, trip_plan

KEEP = "keep"
CANCEL = "cancel"
OPEN = ("clue", "proposed", "inferred", "conflict")  # 아직 결정되지 않은 알림: 사용자가 고를 수 있다
CHANGED_WORDS = re.compile(r"바꿨|바꾸었|반영했|확정했|변경했|옮겼|추가했|등록했|취소했어요|취소했습니다")
# 정리되지 않은 말: 늘어지는 어미, 덧붙임, 화면에 따로 보이는 설명
FILLER = re.compile(r"습니다|답니다|드릴\s*말씀|참고로|반영되지\s*않|기록만|기록해\s*두|안녕|감사|고를\s*것|판정")
# 판정에 없는 일정 종류를 끌어오면 안 된다("배 타고 가자"를 "저녁 약속을 배 타고"로 잇는 것)
KINDS = ("약속", "숙소", "호텔", "렌터카", "렌트카", "항공", "비행기", "체크인")
MAX_CHARS = 110
KEEP_TEXTS = 300

_texts: dict[tuple, str] = {}
_waiting: set[tuple] = set()
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="slack-guide")


def options(row: dict, item, after) -> list[dict]:
    """아직 결정되지 않은 알림에 붙일 고르기. 값은 서버만 알고 화면에는 choice_id로 간다(slack_cards._build)."""
    if row.get("kept") or row.get("user_pick") or row.get("question"):
        return []
    picks = []
    if item is not None and item.type == "appointment" and item.status != "cancelled":
        if row["change"] == "changed" and after:
            picks.append({"value": after.isoformat(), "label": f"{after:%H:%M}로 바꾸기"})
        elif row["change"] == "cancelled":
            picks.append({"value": CANCEL, "label": "약속 취소하기"})
    picks.append({"value": KEEP, "label": "그대로 두기" if picks else "확인했어요"})
    return picks


def allowed(row: dict, state) -> set[str]:
    """answer()가 받을 수 있는 값: 지금 화면에 보인 고르기와 같은 것만."""
    from zoneinfo import ZoneInfo

    from reroute.tools.timeutil import parse_aware
    item = next((i for i in state.items if i.id == row.get("item_id")), None)
    after = parse_aware(row["after"]).astimezone(ZoneInfo(state.tz)) if row.get("after") else None
    return {o["value"] for o in options(row, item, after)}


def _who(alias: str | None) -> str:
    return (alias or "동행자") + "님"


def _spoken(at) -> str:
    """21:00 → "오후 9시", 10:30 → "오전 10시 30분"(Gemma가 말로 옮길 때 쓰는 숫자도 판정에 있게)."""
    hour = at.hour % 12 or 12
    part = "오전" if at.hour < 12 else "오후"
    return f"{part} {hour}시" + (f" {at.minute}분" if at.minute else "")


def _clock(text: str | None) -> str:
    """"19:00" → "19:00(오후 7시)". 시각이 아니면 그대로."""
    if not text or not re.fullmatch(r"\d{1,2}:\d{2}", text):
        return text or ""
    h, m = map(int, text.split(":"))
    return f"{text}({'오전' if h < 12 else '오후'} {h % 12 or 12}시{f' {m}분' if m else ''})"


def facts(notice: dict, row: dict, who: str | None, responder: str | None, app_text: str, after) -> str:
    """Gemma에게 넘기는 판정(사실만). 원문은 앞 대화로 따로 넘긴다."""
    lines = [f"앱 일정: {notice['title']} (앱 시각 {_clock(app_text)})", f"말한 사람: {_who(who)}"]
    if row["change"] == "cancelled":
        lines.append("말한 내용: 이 일정을 취소하자")
    elif after:
        lines.append(f"말한 내용: {after:%H:%M}({_spoken(after)})로 바꾸자")
    else:
        lines.append("말한 내용: 이 일정에 관한 이야기(시각은 말하지 않음)")
    if responder and responder != who:
        lines.append(f"대답한 사람: {_who(responder)}")
    lines.append("판정: " + {
        "confirmed": "모두 동의했다. 사용자가 승인하면 앱에 반영한다",
        "proposed": "제안만 있고 아직 대답이 없다",
        "clue": "확인 전 단서다" + (f"({row['trip_check']})" if row.get("trip_check") else ""),
        "inferred": "화제가 바뀌어 동의했는지 알 수 없다",
        "conflict": "반대가 있어 의견이 엇갈린다",
        "withdrawn": "제안한 사람이 거뒀다",
    }.get(notice["phase"], notice["label"]))
    lines.append("판정한 메시지: 앞 대화의 마지막 줄(그 사람이 실제로 한 말을 짧게 옮겨도 된다. 예: 장소 이름)")
    if notice.get("card_kind") == "vendor":
        lines.append("업체 예약이라 앱에서 바로 바꿀 수 없고 업체 문의만 할 수 있다")
    return "\n".join(lines)


def template(notice: dict, row: dict, who: str | None, responder: str | None, after, asks: bool = True) -> str:
    """Gemma 없이도 정리돼 읽히는 틀 문장: 누가 무엇을 → 누가 동의·반대 → (고를 것이 있으면) 묻기."""
    name, by = notice["title"], _who(who)
    if row["change"] == "cancelled":
        what = f"{name} 일정을 취소하자고 했"
    elif after:
        what = f"{name} 일정을 {after:%H:%M}로 바꾸자고 했"
    else:
        what = f"{name} 이야기를 했"
    phase = notice["phase"]
    other = _who(responder) if responder and responder != who else None
    if phase == "confirmed":
        said = f"{by}이 {what}고, " + (f"{other}이 동의했어요." if other else "모두 동의했어요.")
        return said + (" 바꿀까요?" if asks else "")
    if phase == "conflict":
        said = f"{by}이 {what}고, " + (f"{other}이 반대했어요." if other else "반대 의견이 있었어요.")
    elif phase == "withdrawn":
        return f"{by}이 {what}다가 거뒀어요."
    elif phase == "inferred":
        said = f"{by}이 {what}는데, 동의했는지는 확인되지 않았어요."
    elif phase == "clue" and row.get("trip_check"):
        said = f"{by}이 {what}는데, 이 여행 이야기인지 확실하지 않아요."
    else:
        said = f"{by}이 {what}고, 아직 대답이 없어요."
    return said + (" 어떻게 할까요?" if asks else "")


def checked(text: str | None, facts_text: str, context: list[str], asks: bool = True) -> bool:
    """Gemma 문장을 그대로 써도 되는지. 판정에 없는 숫자·사람, 이미 반영했다는 말, 군더더기, 너무 긴 문장,
    고를 것이 없는데 묻는 말(또는 고를 것이 있는데 두 번 이상 묻는 말)은 버리고 틀 문장을 쓴다."""
    if (not text or len(text) > MAX_CHARS or "\n" in text or CHANGED_WORDS.search(text) or FILLER.search(text)
            or text.count("?") > (1 if asks else 0) or text.count(".") + text.count("?") > 3):
        return False
    said = context[-1] if context else ""  # 판정한 메시지(앞 대화의 마지막 줄): "저녁 약속 9시로 미루자"의 "약속"은 써도 된다
    if any(k in text and k not in facts_text and k not in said for k in KINDS):
        return False
    known = set(re.findall(r"\d+", facts_text))
    if any(n not in known for n in re.findall(r"\d+", text)):
        return False
    people = set(re.findall(r"동행자-[0-9a-f]{4}|동행자[A-Z]", facts_text + "\n" + "\n".join(context)))
    return all(p in people for p in re.findall(r"동행자-[0-9a-f]{4}|동행자[A-Z]", text))


def text(key: tuple, facts_text: str, fallback: str, event_id: str | None, asks: bool = True) -> str:
    """같은 판정이면 한 번 쓴 문장. Gemma 문장이 아직 없으면 틀 문장을 돌려주고 뒤에서 한 번 쓰게 한다."""
    if not local_slack.enabled():
        return fallback
    with _lock:
        if key in _texts:
            return _texts[key]
        if key in _waiting:
            return fallback
        _waiting.add(key)
    context = channel_filter.context(event_id)
    _pool.submit(_write, key, facts_text + f"\n고를 것: {'있음' if asks else '없음'}", fallback, context, asks)
    return fallback


def _write(key: tuple, facts_text: str, fallback: str, context: list[str], asks: bool = True) -> None:
    said = local_slack.guide(facts_text, context)
    with _lock:
        _waiting.discard(key)
        _texts[key] = said if checked(said, facts_text, context, asks) else fallback
        while len(_texts) > KEEP_TEXTS:
            _texts.pop(next(iter(_texts)))


def forget() -> None:
    with _lock:
        _texts.clear()
        _waiting.clear()
        _ASKS.clear()
        _ASKING.clear()


def plan_facts(record: dict) -> str:
    lines = [f"기획: {trip_plan.summary(record)}", f"제안한 사람: {_who(record.get('who'))}"]
    if record["agreed"]:
        lines.append("동의한 사람: " + ", ".join(map(_who, record["agreed"])))
    if record["objected"]:
        lines.append("반대한 사람: " + ", ".join(map(_who, record["objected"])))
    if record.get("time"):
        lines.append(f"시각: {_clock(record['time'])}")
    lines.append("판정: 앱 일정에 없는 새 계획이다")
    return "\n".join(lines)


def plan_template(record: dict) -> str:
    said = f"{_who(record.get('who'))}이 ‘{trip_plan.summary(record)}’ 계획을 제안했어요."
    if record["agreed"]:
        said += f" {', '.join(map(_who, record['agreed']))}이 동의했어요."
    if record["objected"]:
        said += f" {', '.join(map(_who, record['objected']))}은 반대했어요."
    return said


def plan_text(record: dict) -> str:
    key = ("plan", record["event_id"], tuple(record["agreed"]), tuple(record["objected"]))
    return text(key, plan_facts(record), plan_template(record), record["event_id"], asks=False)



# 루티 채팅에서 일정 확정을 확인차 묻는 문장: 루티의 GPT가 쓴다. 바깥 서비스라 Slack 원문·사람은 보내지 않고
# "어느 일정을 어떻게"라는 판정 결과만 보낸다. 누가 동의·반대했는지는 묻는 말에 넣지 않는다
ASK_RULES = """너는 여행 비서 루티다. 동행자 단톡방 대화를 보니 아래 일정 변경이 정해진 것 같다. 앱 일정은 아직 그대로다.
사용자에게 대화에서 이렇게 정해진 게 맞는지, 앱 일정도 바꿀지 확인차 묻는 말을 자연스러운 해요체 한두 문장(60자 안팎)으로 쓴다.
- 아래에 적힌 일정 이름과 시각만 쓴다. 사람·동의·반대 이야기는 쓰지 않는다.
- 인사·덧붙임·"~습니다" 없이, 마지막에 한 번만 묻는다.
- 아직 바꾸지 않았다. "바꿨어요", "반영했어요"라고 쓰지 않는다.
예: 대화를 보니 저녁 약속을 21:00로 미루기로 한 것 같아요. 앱 일정도 이렇게 바꿀까요?"""

_ASKS: dict[str, str] = {}
_ASKING: set[str] = set()
_ask_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="slack-ask")  # Gemma 줄 뒤에 밀리지 않게 따로


class Ask(BaseModel):
    text: str


def ask_facts(notice: dict, row: dict, app_text: str, after) -> str:
    lines = [f"일정: {notice['title']} (지금 앱 시각 {_clock(app_text)})"]
    if row["change"] == "cancelled":
        lines.append("정해진 것 같은 내용: 이 일정을 취소")
    elif after:
        lines.append(f"정해진 것 같은 내용: {after:%H:%M}({_spoken(after)})로 바꾸기")
    if notice.get("card_kind") == "vendor":
        lines.append("업체 예약이라 앱에서 바로 바꾸지 않고 업체에 문의한다")
    return "\n".join(lines)


def ask_template(notice: dict, row: dict, after) -> str:
    name = notice["title"]
    if notice.get("card_kind") == "vendor":
        return f"대화를 보니 {name} 예약을 바꾸기로 한 것 같아요. 업체에 문의할까요?"
    if row["change"] == "cancelled":
        return f"대화를 보니 {name} 일정을 취소하기로 한 것 같아요. 앱 일정에서도 취소할까요?"
    if after:
        return f"대화를 보니 {name} 일정을 {after:%H:%M}로 바꾸기로 한 것 같아요. 앱 일정도 이렇게 바꿀까요?"
    return f"대화를 보니 {name} 일정이 바뀐 것 같아요. 앱 일정도 바꿀까요?"


def _ask_ok(text: str, facts_text: str) -> bool:
    return checked(text, facts_text, [], asks=True) and not re.search(r"동행자|동의|반대", text)


def ask_text(key: str, facts_text: str, fallback: str, model_factory) -> str | None:
    """GPT 문장이 준비됐으면 돌려주고, 아니면 한 번만 뒤에서 쓰게 하고 None. model_factory()가 None이면 틀 문장."""
    with _lock:
        if key in _ASKS:
            return _ASKS[key]
        if key in _ASKING:
            return None
        _ASKING.add(key)

    def write():
        said = fallback
        try:
            model = model_factory()
            if model is not None:
                got = model.with_structured_output(Ask).invoke([("system", ASK_RULES), ("human", facts_text)]).text.strip()
                if _ask_ok(got, facts_text):
                    said = got
        except Exception:  # noqa: BLE001 — 선택 기능. 모델 장애 때는 틀 문장으로 묻는다
            said = fallback
        with _lock:
            _ASKS[key] = said
            _ASKING.discard(key)

    _ask_pool.submit(write)
    return None
