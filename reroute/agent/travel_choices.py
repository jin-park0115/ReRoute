"""직전 카드에 실제로 표시한 이동 대안만 순번 또는 비용으로 선택한다."""

from copy import deepcopy
from uuid import uuid4

from reroute.agent import chat, travel_query
from reroute.gates.recheck import recheck
from reroute.tools import calc
from reroute.tools.alternatives import find_alternatives
from reroute.tools.presentation import proposal_options


def _version(state):
    return ([(i.id, i.revision, i.status) for i in state.items], deepcopy(state.traveler))


def _options(s):
    state = s["state"]
    pending = [p for p in state.proposals if p.status == "pending_approval"]
    if len(pending) != 1:
        return None, []
    proposal = pending[0]
    event = s["events"].get(proposal.source_event_id)
    if not event or event.type != "flight_arrival_changed" or not recheck(proposal, state)["ok"]:
        return None, []
    options = proposal_options(s["steps"], proposal)
    if not options:
        return None, []
    # 예산 등 설정이 바뀌었어도 과거 계산에서 통과한 후보를 그대로 노출하지 않는다.
    current = find_alternatives(state, calc.propagate_delay(state, event), state.traveler)
    valid = {a.id for a in current if a.passed}
    choices = [a for a in options if a["id"] in valid and a["pass"]]
    if not any(a["id"] == proposal.alternative_id for a in choices):
        return None, []
    return proposal, choices


def is_current(s, card):
    if "_travel_version" not in card:
        return True
    if "_choice_ids" not in card and "_paired" not in card:
        # 직접 요청한 거절은 이동 후보가 없어도 가능하다.
        return card["_travel_version"] == _version(s["state"]) and any(
            p.proposal_id == card["action"]["proposal_ref"] and p.status == "pending_approval"
            for p in s["state"].proposals
        )
    return _matches(s, card, *_options(s))


def _matches(s, card, proposal, choices):
    action = card["action"]
    return bool(proposal and proposal.proposal_id == action["proposal_ref"]
                and card["_travel_version"] == _version(s["state"])
                and action.get("chosen_instead", proposal.alternative_id) in {a["id"] for a in choices})


def attach(s, card, ids):
    """보조 거절 버튼도 기존 단일 사용 확인 경로를 거친다. 내부 정보는 대화에 넣지 않는다."""
    action = card["action"]
    state = s["state"]
    s["cards"] = {key: value for key, value in s["cards"].items() if "_travel_version" not in value}
    stored = s["cards"][card["card_id"]]
    stored["_travel_version"] = _version(state)
    if card.get("travel"):
        stored["_choice_ids"] = ids
    if action["type"] == "user_approved":
        reject_id = f"CARD-{uuid4().hex[:12]}"
        card["reject_card_id"] = reject_id
        stored["_paired"] = reject_id
        s["cards"][reject_id] = {
            "action": {"type": "user_rejected", "proposal_ref": action["proposal_ref"], "reason": "custom"},
            "_travel_version": stored["_travel_version"], "_paired": card["card_id"],
        }


def reply(s, text):
    query = travel_query.parse(text)
    if query is None:
        return None

    def answer(message):
        return {"reply": message, "card": None, "action": None, "by": "rules", "llm_calls": 0,
                "intent": {"kind": "pick"}}

    if isinstance(query, int) and s.get("chat_options"):
        # 일정 충돌 후보의 순서와 이동 대안의 순서가 섞이지 않게 한다.
        picked = chat.pick_option(f"{query}번", s["chat_options"])
        result = {**answer(picked["reply"]), **picked} if picked else answer(
            f"앞서 보여 드린 일정 후보는 {len(s['chat_options'])}개예요.")
        if not result["card"]:
            result["_retry_schedule"] = True
        return result
    if query == "clarify":
        return answer("어떤 후보를 원하시나요? 선택할 번호나 이동 수단을 하나만 알려 주세요.")
    state = s["state"]
    proposal, choices = _options(s)
    if isinstance(query, int) and not proposal:
        return answer("선택할 후보가 없어요. 원래 요청을 다시 보내 최신 후보를 확인해 주세요.")
    if not proposal:
        return answer("지금 비교할 수 있는 이동 제안이 없어요. 최신 일정과 대기 중인 제안을 확인해 주세요.")
    selected = proposal.alternative_id
    if query != "list":
        last = s["chat"][-1].get("card") if s["chat"] else None
        retry_at, retry_id = s.get("travel_retry", (None, None))
        key = retry_id if retry_at == len(s["chat"]) else last and last["card_id"]
        previous = s["cards"].get(key)
        if (not previous or "_choice_ids" not in previous or (not previous["_choice_ids"] and query != "cheaper")
                or not _matches(s, previous, proposal, choices)):
            return answer("원래 요청을 다시 보내 최신 후보를 확인해 주세요. 이동편은 ‘이동 대안 보여줘’로 비교할 수 있어요.")
        ids = previous["_choice_ids"]
        by_id = {a["id"]: a for a in choices}
        if not set(ids) <= by_id.keys():
            return answer("이동 조건이 바뀌었어요. 최신 대안을 다시 확인해 주세요.")
        if query == "cheaper":
            reference = previous["action"].get("chosen_instead", selected)
            choices = [a for a in choices if a["cost"] < by_id[reference]["cost"]]
            if not choices:
                return answer("지금 조건에 맞는 이동 대안 중 더 저렴한 후보는 없어요.")
            choices.sort(key=lambda a: a["cost"])
            selected = choices[0]["id"]
        else:
            if query > len(ids):
                return {**answer(f"앞서 보여 드린 이동 후보는 {len(ids)}개예요. 번호를 다시 확인해 주세요."),
                        "_retry_card": key}
            selected = ids[query - 1]
            choices = [by_id[key] for key in ids]

    result = chat.respond(chat.Intent(kind="approve", alternative_id=selected), state)
    card = result["card"]
    if not card:
        return answer(result["reply"])
    names = {a["id"]: a["name"] for a in state.alternatives}
    if selected != proposal.alternative_id:
        card["text"] = (f"{names[proposal.alternative_id]} 추천을 거절하고 선호 대안으로 "
                        f"{names[selected]} 저장할까요? 현재 일정은 유지돼요.")
    else:
        card["text"] = f"추천 이동 수단은 {names[selected]}입니다. 앱 일정에 반영할까요?"
    card["travel_options"] = [
        {"name": names[a["id"]], "cost": a["cost"], "arrive": a["arrive"],
         "reason": a["reason"], "recommended": a["id"] == proposal.alternative_id}
        for a in choices
    ]
    return {**answer(card["text"]), "card": card, "_choice_ids": [a["id"] for a in choices]}
