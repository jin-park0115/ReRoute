"""확실한 두 요청만 분리한다. 첫 카드 확인 전에는 다음 요청을 평가하지 않는다."""

import re
from datetime import UTC, datetime
from typing import Any

from reroute.agent import chat
from reroute.tools import clock, schedule
from reroute.types import TripState

_ENDINGS = {"늦추고": "늦춰", "미루고": "미뤄", "당기고": "당겨", "바꾸고": "바꿔",
            "옮기고": "옮겨", "추가하고": "추가해"}
_JOIN = re.compile(r"(늦추고|미루고|당기고|바꾸고|옮기고|추가하고|줘[,.]?\s+그리고)\s*,?\s*")
_CONTACT = re.compile(r"(호텔|숙소)(에도|에|도)?\s*(연락|문의)\s*(해야\s*할지|이?\s*필요한지)\s*(확인해|알려)\s*(줘|주세요)")
_STATUS = re.compile(r"(호텔|숙소|렌터카|약속|항공편|비행기|입장권)(은|는|도)?\s*(상태(도|를)?\s*(확인해|알려)\s*(줘|주세요)|어떻게\s*됐어|어때)")
_ADD = re.compile(rf"(오늘|내일|모레)?\s*{chat.CLOCK}\s*[가-힣A-Za-z][가-힣A-Za-z ]*추가해\s*(줘|주세요)")
_EDIT = re.compile(rf"(저녁\s*|점심\s*|아침\s*)?약속(을|은)?\s*(((?:\d{{1,3}}|한|두|세|네)\s*시간\s*)?(\d{{1,3}}\s*분\s*)?(늦춰|미뤄|당겨)|((오늘|내일|모레)\s*)?{chat.CLOCK}(으)?로\s*(바꿔|옮겨))\s*(줘|주세요)")


def _unique(intent: chat.Intent, state: TripState) -> bool:
    item = next((i for i in state.items if i.id == intent.item_id), None)
    return bool(item and item.status != "cancelled" and sum(i.type == item.type for i in state.items) == 1)


def split_request(text: str, state: TripState, now: datetime | None = None) -> tuple[chat.Intent, chat.Intent] | None:
    """단일 요청은 None, 모호한 복합 요청은 한쪽만 실행되지 않도록 둘 다 unclear."""
    parts = _JOIN.split(clock.plain(text).strip().rstrip(".!?"))
    if len(parts) == 1:
        return None
    unclear = chat.Intent(kind="unclear"), chat.Intent(kind="unclear")
    if len(parts) != 3 or re.search(rf"{chat.UNSURE}|말고|승인|거절|취소|하지|보내|만약", text):
        return unclear
    head, join, tail = parts
    head += _ENDINGS.get(join, "") + "줘"
    intents = []
    for index, part in enumerate((head, tail)):
        if _ADD.fullmatch(part) and part.count("추가") == 1 and not re.search(r"그리고|또는|아니면|말아", part):
            intent = chat.by_rules(part, state, now)
            if intent.kind != "add" or not intent.at or not intent.title:
                return unclear
        elif _EDIT.fullmatch(part):
            intent = chat.by_rules(part, state, now)
            if intent.kind != "edit" or not _unique(intent, state) or not (intent.minutes or intent.at):
                return unclear
        elif index and (_STATUS.fullmatch(part) or _CONTACT.fullmatch(part)):
            intent = chat.by_rules(part.split()[0] + " 상태", state, now)
            if intent.kind != "status" or not _unique(intent, state):
                return unclear
            if _CONTACT.fullmatch(part):
                if intents[0].kind != "edit":
                    return unclear
                intent.query = intents[0].item_id  # 확인 후 변경된 약속에서 숙소까지의 이동을 다시 계산
        else:
            return unclear
        intents.append(intent)
    return intents[0], intents[1]


def unclear_half(text: str, pair: tuple[chat.Intent, chat.Intent], state: TripState, now: datetime | None) -> dict[str, Any] | None:
    """두 요청의 시각을 말한 순서대로 보고, 오전인지 오후인지 모르는 첫 시각을 되묻는다. 답을 들으면 다음 시각을 본다.
    하나로 정해지는 시각은 그 시각으로 고친다."""
    text = clock.plain(text).strip()
    head, _, tail = _JOIN.split(text)
    for part, start, intent in ((head, 0, pair[0]), (tail, len(head) + text[len(head):].index(tail), pair[1])):
        if intent.kind not in ("add", "edit") or not intent.at:
            continue
        item = next((i for i in state.items if i.id == intent.item_id), None)
        both = chat.halves(part, intent.at, state, item, now)
        if len(both) > 1:
            pos = start + clock.find(part, both[0].hour).start(2)
            return chat.ask_half(text, item.display_name if item else intent.title or "새 일정", both, pos=pos)
        if both:
            intent.at = both[0].isoformat()
    return None


def respond_next(intent: chat.Intent, state: TripState, now: datetime | None = None) -> dict[str, Any]:
    """확정 뒤 상태로 새 확인 카드 또는 조회 결과만 만든다."""
    if intent.kind not in {"edit", "add", "status"} or (intent.kind == "status" and not _unique(intent, state)):
        return {"reply": "다음 요청의 일정을 다시 알려 주세요.", "action": None, "card": None}
    out = chat.respond(intent, state, now)
    if intent.kind == "status" and intent.query:
        appointment = next((i for i in state.items if i.id == intent.query and i.type == "appointment"), None)
        conflicts = schedule.conflicts(state, appointment, now or datetime.now(UTC)) if appointment else []
        warning = next((c for c in conflicts if c.other_id == intent.item_id), None)
        guidance = warning.step if warning else "예상 도착 시각이 체크인 마감보다 늦다면 호텔에 미리 연락하세요."
        if warning and warning.kind == "hotel_deadline":
            guidance += " 호텔에 미리 연락하세요."
        out["reply"] += f"\n{guidance}\n문의 초안 (미발송) “안녕하세요. 체크인 마감 이후에도 입실할 수 있을까요?”"
    return out
