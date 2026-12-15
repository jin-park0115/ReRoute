"""여행 비서 챗봇 1단계 (#33). AI는 말을 해석(Intent)만 하고, 답·실행은 코드가 한다.

- 상태 질문은 여행 상태에서 코드가 문장을 만든다(근거 없는 주장 0건).
- 바꾸는 명령(승인·거절·옵션)은 확인 카드만 만든다. 실행은 서버가 [바꾸기]를 받은 뒤 기존 경로로.
- 녹화가 없어 AI가 해석하지 못하면(cached의 CacheMiss 등) 정해진 말만 키워드 규칙으로 해석한다.
"""

import json
import re
from typing import Any, Literal
from zoneinfo import ZoneInfo

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from reroute.agent import agent
from reroute.agent.cache import CacheMiss
from reroute.tools import policy
from reroute.tools.timeutil import parse_aware
from reroute.types import TripState

Kind = Literal["status", "approve", "reject", "answer", "option", "edit", "out_of_scope", "unclear"]


class Intent(BaseModel):
    """사용자 말 한 줄의 해석. 값 검사는 실행하는 코드가 한다."""
    kind: Kind
    item_id: str | None = None         # status: 물어본 일정
    alternative_id: str | None = None  # approve: 사용자가 고른 대안
    reason: policy.Reason | None = None  # reject: 거절 사유
    field: str | None = None           # answer: 질문 항목(예: traveler.checked_bag)
    name: str | None = None            # option: 옵션 이름
    value: Any = None                  # answer·option 값


HELP = "무엇을 도와드릴까요? 예: '렌터카 어떻게 됐어?', '택시로 해줘', '그 제안 싫어, 너무 비싸', '예산 3만 원으로'"
OUT_OF_SCOPE = "이 여행 일정과 관련된 것만 도와드릴 수 있어요."
NOT_YET = "일정 수정·추가는 아직 준비 중이에요. 지금은 상태 확인, 제안 승인·거절, 설정 변경을 도와드려요."
OPTION_LABEL = {"max_extra_cost": "추가 비용 한도", "max_transfers": "환승 횟수 한도"}
STATUS_KO = {"booked": "예약대로", "at_risk": "영향 있음", "rescheduled": "변경됨", "unresolved": "미해결",
             "cancelled": "취소됨"}


# --- 해석 ---

def by_rules(text: str, state: TripState) -> Intent:
    """녹화 없는 문장의 대체 해석. shortcut: 정해진 표현만 안다, 실제 모델이 있으면 interpret가 AI를 먼저 쓴다."""
    t = text.strip()
    if re.search(r"날씨|맛집|식당|관광지|환율", t):
        return Intent(kind="out_of_scope")
    if re.search(r"어떻게 됐|어때|상태|됐어\?|됐나", t):
        return Intent(kind="status", item_id=_item_by_words(t, state))
    if re.search(r"싫|거절|별로|안 할|비싸", t):
        reason = ("cost_over" if re.search(r"비싸|비용|돈|예산", t) else "transfer_inconvenient" if re.search(r"환승|갈아", t)
                  else "time_mismatch" if re.search(r"늦|시간", t) else "custom")
        return Intent(kind="reject", reason=reason)
    if re.search(r"늦춰|당겨|미뤄|추가해", t):
        return Intent(kind="edit")
    if m := re.search(r"예산\D*?(-?\d+)\s*(만)?\s*원", t):
        return Intent(kind="option", name="max_extra_cost", value=int(m[1]) * (10000 if m[2] else 1))
    if m := re.search(r"환승\D*?(\d+)\s*(번|회)", t):
        return Intent(kind="option", name="max_transfers", value=int(m[1]))
    if re.search(r"수하물|짐", t) and re.search(r"있|없", t):
        return Intent(kind="answer", field="traveler.checked_bag", value="없" not in t)
    if re.search(r"해\s*줘|해 주세요|승인|그걸로|좋아|바꿔|할게", t):
        return Intent(kind="approve", alternative_id=_last_alternative(t, state))
    return Intent(kind="unclear")


def _item_by_words(text: str, state: TripState) -> str | None:
    words = {"rental": r"렌터카|차", "appointment": r"약속", "hotel": r"숙소|호텔", "flight": r"항공|비행", "ticket": r"입장권|박물관"}
    for kind, pattern in words.items():
        if re.search(pattern, text):
            return next((i.id for i in state.items if i.type == kind), None)
    return None


def _last_alternative(text: str, state: TripState) -> str | None:
    """'택시 말고 리무진으로'처럼 둘 다 나오면 뒤에 나온 것을 고른 것으로 본다."""
    found = [(text.rfind(a["name"].split()[0]), a["id"]) for a in state.alternatives if a["name"].split()[0] in text]
    return max(found)[1] if found else None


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
          "option=설정 변경(options 중 하나, 금액은 원 단위 정수), edit=일정 수정·추가, out_of_scope=여행 일정과 무관, "
          "unclear=애매함. id는 주어진 목록에 있는 것만 쓴다.")


def interpret(text: str, state: TripState, mode: str | None) -> tuple[Intent, str, int]:
    """(해석, 'ai'|'rules', AI 호출 수). mode가 None이면 AI를 부르지 않는다(하루 상한 도달 등)."""
    if mode is None:
        return by_rules(text, state), "rules", 0
    model = agent.make_model(mode).with_structured_output(Intent)
    try:
        intent = model.invoke([SystemMessage(PROMPT), HumanMessage(f"여행 정보: {_context(state)}\n사용자: {text}")])
    except CacheMiss:  # 녹화 없는 문장: 유료 호출 없이 규칙으로
        return by_rules(text, state), "rules", 0
    except OutputParserException:  # 모델 답이 Intent 형식에 안 맞음
        intent = None
    if not isinstance(intent, Intent):
        return by_rules(text, state), "rules", 1
    return intent, "ai", 1


# --- 답과 확인 카드 (코드) ---

def _hm(at: str, state: TripState, fmt: str = "%H:%M") -> str:
    return parse_aware(at).astimezone(ZoneInfo(state.tz)).strftime(fmt)


def _alt_name(state: TripState, alt_id: str | None) -> str:
    return next((a["name"] for a in state.alternatives if a["id"] == alt_id), alt_id or "?")


def status_text(state: TripState, item_id: str | None) -> str:
    item = next((i for i in state.items if i.id == item_id), None) or next((i for i in state.items if i.type == "rental"), None)
    if item is None:
        return "어떤 일정을 물어보신 건지 모르겠어요. 일정 이름으로 다시 말씀해 주세요."
    name = getattr(item, "name", item.id)
    if item.type != "rental":
        return f"{name}: {STATUS_KO.get(item.status, item.status)}" + (f" ({item.home_card})" if getattr(item, "home_card", None) else "")
    match getattr(item, "vendor_status", None):
        case "waiting":
            return f"{name}: 업체 확인 대기 중이에요. 픽업 변경을 요청했고 회신 마감은 {_hm(item.reply_deadline, state)}이에요."
        case "confirmed":
            return f"{name}: 업체가 확인했어요. {_hm(item.pickup_at, state, '%m/%d %H:%M')} 픽업이에요."
        case "timeout":
            return f"{name}: 회신 마감까지 업체 확인을 못 받았어요(미확인). 다른 이동 수단을 함께 안내해 드려요."
        case "declined":
            return f"{name}: 업체가 변경을 거절했어요. 다른 이동 수단을 안내해 드려요."
    pending = next((p for p in state.proposals if p.status == "pending_approval"), None)
    if pending:
        return (f"{name}: 제안 단계예요. {_alt_name(state, pending.alternative_id)} 이동 제안({pending.proposal_id})이 "
                f"승인을 기다리고 있고, 렌터카 예약은 아직 그대로예요.")
    return f"{name}: {STATUS_KO.get(item.status, item.status)}, {_hm(item.pickup_at, state)} 픽업이에요."


def _won(n: int) -> str:
    return f"{n // 10000}만 원" if n and n % 10000 == 0 else f"{n:,}원"


def respond(intent: Intent, state: TripState) -> dict[str, Any]:
    """{reply, card, action}. card가 있으면 [바꾸기] 뒤에, action만 있으면 바로 실행할 사용자 이벤트."""
    out: dict[str, Any] = {"reply": HELP, "card": None, "action": None}
    pending = [p for p in state.proposals if p.status == "pending_approval"]
    match intent.kind:
        case "status":
            out["reply"] = status_text(state, intent.item_id)
        case "out_of_scope":
            out["reply"] = OUT_OF_SCOPE
        case "edit":
            out["reply"] = NOT_YET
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


def reply(text: str, state: TripState, mode: str | None) -> dict[str, Any]:
    intent, by, calls = interpret(text, state, mode)
    return {**respond(intent, state), "intent": intent.model_dump(exclude_none=True), "by": by, "llm_calls": calls}
