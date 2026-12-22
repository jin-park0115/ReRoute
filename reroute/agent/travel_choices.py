"""직전 카드에 실제로 표시한 이동 대안만 순번 또는 비용으로 선택한다."""

import re
from copy import deepcopy
from uuid import uuid4

from reroute.agent import chat, travel_query
from reroute.gates.recheck import recheck
from reroute.tools import calc, schedule
from reroute.tools.alternatives import find_alternatives
from reroute.tools.presentation import proposal_options, travel_details
from reroute.tools.timeutil import add_minutes, parse_aware


def _version(state):
    return ([(i.id, i.revision, i.status) for i in state.items], deepcopy(state.traveler),
            deepcopy(state.alternatives), deepcopy(state.legs))


def _pending(state):
    """지금 승인할 수 있는 제안. 같은 편의 새 소식으로 근거가 바뀐 이전 제안은 세지 않는다."""
    return [p for p in state.proposals if p.status == "pending_approval" and recheck(p, state)["ok"]]


def _options(s):
    state = s["state"]
    pending = _pending(state)
    if len(pending) != 1:
        return None, []
    proposal = pending[0]
    event = s["events"].get(proposal.source_event_id)
    if not event or event.type != "flight_arrival_changed":
        return None, []
    options = proposal_options(s["steps"], proposal)
    if not options:
        return None, []
    # 예산 등 설정이 바뀌었어도 과거 계산에서 통과한 후보를 그대로 노출하지 않는다.
    current = find_alternatives(state, calc.propagate_delay(state, event), state.traveler)
    valid = {a.id: a for a in current if a.passed}
    choices = []
    for row in options:
        fresh = valid.get(row["id"])
        if fresh and row["pass"]:
            # 표시 순서와 후보 범위는 유지하고 변경된 수하물·이동 조건을 반영한다.
            choices.append({**row, "arrive": fresh.arrive.isoformat(), "cost": fresh.cost, "reason": fresh.reason})
    if not any(a["id"] == proposal.alternative_id for a in choices):
        return None, []
    return proposal, choices


def meeting_card(s, before):
    """약속 승인 후 해당 약속을 지킬 이동편이 하나로 좁혀졌을 때만 별도 승인 카드를 준다."""
    proposal, choices = _options(s)
    if not proposal or len(choices) != 1 or any(p.proposal_id == proposal.proposal_id for p in before.proposals):
        return None
    edited = s["state"].schedule_log[-1]["item_id"]
    if edited not in (choices[0].get("kept") or []):
        return None
    intent = chat.Intent(kind="approve", alternative_id=proposal.alternative_id)
    card = chat.respond(intent, s["state"])["card"]
    if card:
        card["text"] = "이 이동편을 앱 일정에 반영할까요?"
        if proposal.rental_item_ids:
            card["text"] += " 렌터카 문의는 시연용으로만 기록하고 실제로 보내지 않아요."
    return card


def card_details(s, action):
    """직접 선택한 교통편도 목록과 같은 조건으로 표시한다."""
    details = travel_details(s["state"], s["steps"], action)
    if not details:
        return None
    proposal, choices = _options(s)
    if not proposal or proposal.proposal_id != action.get("proposal_ref"):
        return details
    selected = action.get("chosen_instead", proposal.alternative_id)
    current = next((a for a in choices if a["id"] == selected), None)
    if not current:
        return None
    return {**details, "arrive": current["arrive"], "cost": current["cost"]}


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


def _checkin_margin(state, arrival):
    hotels = [i for i in state.items if i.type == "hotel" and i.status != "cancelled"]
    if len(hotels) != 1 or not getattr(hotels[0], "checkin_until", None):
        return "체크인 마감 시각을 확인해 주세요."
    deadline = schedule._local(hotels[0].checkin_until, state)
    gap = schedule._mins(deadline, schedule._local(arrival, state))
    if gap < 0:
        return f"체크인 마감({deadline:%H:%M})보다 {-gap}분 늦어요."
    if not gap:
        return f"체크인 마감({deadline:%H:%M})과 같은 시각이라 여유가 없어요."
    return f"체크인 마감({deadline:%H:%M})까지 {gap}분 여유가 있어요."


MODES = ("콜택시", "택시", "리무진", "시내버스")


def _lodging_reply(s, choices, modes, *, show_margin, flight_delay=0, delay=0, affected=None,
                   total=None, base=None, withdraw=False, last_train=False):
    """공항→숙소 직행 기준으로 수단별 소요 시간·비용·도착 예상을 문장으로 만든다."""
    options = {a["id"]: a for a in s["state"].alternatives}
    excluded, late = [], {affected}
    if s.get("gmail"):  # 조회한 이동편은 예제와 이름이 달라 종류(택시·대중교통)로 찾고, 뺀 이동편은 이유를 알린다
        kinds = {"taxi" if "택시" in m else "public" for m in modes}
        asked = {k: a["name"] for k, a in options.items() if a.get("mode") in kinds}
        modes = [asked[a["id"]] for a in choices if a["id"] in asked]
        if affected:
            late = {n for n in modes if ("택시" in n) == ("택시" in affected)}
        excluded = [(asked[a["id"]], a) for a in proposal_options(s["steps"], _pending(s["state"])[0])
                    if not a["pass"] and a["id"] in asked]
    durations = []
    lines, costs = ["공항에서 숙소로 바로 가는 기준이에요."], []
    if flight_delay:
        lines.append(f"항공편 도착이 기존 예상보다 {flight_delay}분 더 늦어진다고 가정했어요.")
    if withdraw:
        lines.append("수하물 지연 가정을 빼고 원래 예상 시간으로 계산했어요.")
    if total is not None:
        difference = f"추가 지연은 {delay}분이에요." if delay >= 0 else f"{-delay}분 빨라져요."
        lines.append(f"수하물 총 {total}분으로 가정했어요. 기존 {base}분 대비 {difference}")
    elif delay < 0:
        lines.append(f"공항에서 기존 예상보다 {-delay}분 일찍 출발한다고 가정했어요.")
    elif delay and (affected is None or late & set(modes)):
        basis = f"{affected} 탑승" if affected else ("수하물 수령" if flight_delay else "공항 출발")
        lines.append(f"{basis}이 {delay}분 더 늦어지고 이동 시간은 같다고 가정했어요.")
    for mode in dict.fromkeys(modes):
        rows = ([a for a in choices if options.get(a["id"], {}).get("name") == mode]
                or [a for a in choices if options.get(a["id"], {}).get("name", "").startswith(mode)])
        if len(rows) != 1:
            lines.append(f"{mode}의 현재 비용과 도착 시각은 확인할 수 없어요.")
            continue
        row = rows[0]
        costs.append(row["cost"])
        minutes = options[row["id"]].get("travel_min")
        timing = "소요 시간 확인 필요" if minutes is None else f"약 {minutes}분"
        if minutes is not None:
            durations.append((minutes, mode))
        shift = flight_delay + (delay if affected is None or mode in late else 0)
        eta = add_minutes(parse_aware(row["arrive"]), shift).isoformat()
        lines.append(f"{mode} {timing} · 예상 비용 {row['cost']:,}원 · 숙소 도착 예상 {chat._hm(eta, s['state'], '%m/%d %H:%M')}")
        if show_margin:
            lines.append(_checkin_margin(s["state"], eta))
    for name, row in excluded:
        cost = "요금 확인 필요" if row["cost"] is None else f"{row['cost']:,}원"
        basis = " (추가 지연 전 계산)" if delay or flight_delay else ""
        lines.append(f"{name} · {cost} · 제외{basis}: {row['reason']}")
    if len(durations) == 2:
        (fast, name), (slow, _) = sorted(durations)
        lines.append(f"{name} 이용 시 {slow - fast}분 더 빨라요." if fast != slow else "예상 소요 시간은 같아요.")
    if len(costs) == 2:
        lines.append(f"비용 차이는 {abs(costs[0] - costs[1]):,}원이에요.")
    if last_train or any("택시" not in m for m in modes):
        lines.append("실제 운행 여부와 막차 시각은 확인이 필요해요.")
    return "\n".join(lines)


def lodging_transport(s, *, modes=None, include_margin=False):
    """문장 해석 없이 공항→숙소 이동 정보를 계산한다. 세션은 바꾸지 않는다.

    다음 질문이 이어받을 문맥은 reply 경로와 같이 out["_travel_info"]로 돌려주고 api가 세션에 저장한다.
    """
    modes = list(MODES if modes is None else modes)
    if unknown := set(modes) - set(MODES):
        raise ValueError(f"지원하지 않는 이동 수단: {sorted(unknown)}")
    if not modes:
        return None
    out = {"card": None, "action": None, "llm_calls": 0, "by": "rules",
           "intent": {"kind": "ask", "query": None}}
    proposal, choices = _options(s)
    if not proposal:
        return {**out, "reply": "지금 비교할 수 있는 이동 제안이 없어요. 최신 일정을 확인해 주세요."}
    out["_travel_info"] = (proposal.proposal_id, "direct", tuple(dict.fromkeys(modes)), (0, None),
                           False, _version(s["state"]), 0)
    return {**out, "reply": _lodging_reply(s, choices, modes, show_margin=include_margin)}


def _travel_info(s, text):
    """이동편 질문은 현재 유효한 후보의 정보만 보여 주고 승인 카드는 만들지 않는다."""
    t = re.sub(r"\s+", "", text)
    if re.fullmatch(r"택시(?:비|요금)(?:는|은)?(?:얼마까지괜찮아(?:요)?|(?:예산|한도)(?:알려줘|얼마야)?)",
                    t.rstrip(".?!？")):
        budget = s["state"].traveler.get("max_extra_cost")
        message = (f"이번 여행의 추가 비용 한도는 {budget:,}원이에요." if budget is not None
                   else "이번 여행에는 추가 비용 한도를 정하지 않았어요.")
        return {"reply": message, "card": None, "action": None, "intent": {"kind": "ask", "query": text},
                "by": "rules", "llm_calls": 0}
    route = t.split("말고")[-1]
    modes = re.findall(r"콜택시|택시|리무진|시내버스", route)
    previous = s.get("travel_info")
    last = s["chat"][-1] if s.get("chat") else {}
    recent = previous and previous[0] == last.get("id")
    compare = recent and len(previous) >= 4 and len(previous[3]) == 2 and re.fullmatch(
        r"(?:그럼|그러면)?(?:몇분|얼마나|얼마|시간|비용|요금)(?:이나|나)?차이(?:야|예요|나요|나|나나요)?[?？]?", t)
    margin = re.search(r"체크인|숙소마감|호텔마감", t) and re.search(r"여유|남|늦|가능|괜찮|맞출|전에|되나|될까", t)
    margin_follow = recent and not modes and margin and re.fullmatch(
        r"(?:그럼|그러면)?(?:호텔|숙소)?체크인(?:마감)?(?:까지|은|에)?(?:얼마나|몇분)?(?:여유|남|늦|가능|괜찮|맞출)[가-힣]*[?？]?", t)
    correction = recent and not modes and len(previous) >= 6 and previous[5] and re.fullmatch(
        r"(?:아니[,，]?|그럼)?(?:추가가아니라|(?:\d{1,3}분)(?:더)?말고)?"
        r"(?:(?:짐|수하물|캐리어)(?:은|는|이|가)?)?(?:(총|전체)(\d{1,3})분|(\d{1,3})분더)"
        r"(?:걸려|걸려요|걸리면|야|이야|이에요)?[.!?？]?", t)
    withdraw = recent and len(previous) >= 6 and previous[5] and re.fullmatch(
        r"(?:아니[,，]?)?(?:아까)?(?:더걸리는거아니야|추가지연없어|(?:수하물|짐)?(?:지연|가정|\d{1,3}분)(?:은|는|을|를)?(?:잊어줘|빼줘))[.!]?", t)
    flight_fix = recent and len(previous) >= 8 and previous[7] and re.fullmatch(
        r"(?:아니[,，]?)?(?:항공편|비행기)(?:은|는|이|가)?(?:도착이?)?(\d{1,3})분더(?:늦어|늦어요|늦으면|지연돼|밀려)[.!?？]?", t)
    if correction or withdraw or flight_fix:
        margin = True
    if compare or margin_follow or correction or withdraw or flight_fix:
        modes = previous[3]
    if not modes:
        return None
    follow = flight_fix or withdraw or correction or compare or margin_follow or (recent and re.fullmatch(r"(?:그럼|그러면)?(?:콜택시|택시|리무진|시내버스)(?:은|는|도)[?？]?", t))
    price = re.search(r"얼마|비용차이|요금차이|더비싸", t)
    arrival = re.search(r"몇시|언제.*도착|도착.*언제|도착시각|도착시간", t) and re.search(r"호텔|숙소|체크인", t)
    duration = re.search(r"몇분|얼마나걸|소요시간|시간차이|더빨|더빠|더느|걸릴까|걸려요", t)
    meeting = re.search(r"약속|친구", t) and re.search(r"늦|도착|맞출|갈수있", t)
    if "막차" in t and re.search(r"몇시|언제|남았|탈수있|끊겼|체크인|도착할|맞출", t):
        return {"card": None, "action": None, "llm_calls": 0, "by": "rules",
                "intent": {"kind": "ask", "query": text},
                "reply": "현재 이동 제안에는 막차 시간표가 없어요. 탑승 정류장과 노선의 오늘 운행 시간을 확인해 주세요."}
    if duration and re.search(r"배차|대기|기다려|기다리면|몇분뒤|몇분후|호출|정류장까지", t):
        return {"card": None, "action": None, "llm_calls": 0, "by": "rules",
                "intent": {"kind": "ask", "query": text},
                "reply": "현재 제안에는 승차 대기 시간이나 정류장까지의 이동 시간이 없어요. 배차 정보와 탑승 위치를 확인해 주세요."}
    if not (price or arrival or follow or duration or meeting or margin):
        return None
    out = {"card": None, "action": None, "llm_calls": 0, "by": "rules",
           "intent": {"kind": "ask", "query": text}}
    proposal, choices = _options(s)
    if not proposal or (follow and (previous[1] != proposal.proposal_id
                                    or len(previous) < 7 or previous[6] != _version(s["state"]))):
        return {**out, "reply": "지금 비교할 수 있는 이동 제안이 없어요. 최신 일정을 확인해 주세요."}
    # 항공 지연 대안은 공항에서 숙소로 가는 구간만 계산한다.
    scope = "direct"
    if follow:
        scope = previous[2]
    elif re.search(r"(?:호텔|숙소)에서|(?:호텔|숙소)출발|공항(?:까지|으로|에가)", route):
        scope = "reverse"
    elif re.search(r"들렀|들러|들리면|거쳐|경유|만나고|만났다|만난(?:뒤|다음|후)|먹고|식사후|약속(?:후|끝)|박물관|식당", route):
        scope = "via"
    elif re.search(r"친구집|약속장소|회사까지|역까지|터미널까지", route):
        scope = "other"
    elif meeting and not re.search(r"호텔|체크인|숙소", route):
        scope = "meeting"
    delay, affected = previous[4] if follow else (0, None)
    baggage = previous[5] if follow else bool(re.search(r"짐|수하물|캐리어", route))
    flight_delay = previous[7] if follow and len(previous) > 7 else 0
    if flight_fix:
        flight_delay = int(flight_fix[1])
    if flight_delay and (correction or withdraw) and not re.search(r"짐|수하물|캐리어", t):
        return {**out, "_travel_info": previous[1:],
                "reply": "항공편과 수하물 중 어느 쪽 지연을 바꿀까요? ‘비행기가 10분 더 늦어’처럼 알려 주세요."}
    # 두 값이 독립적인 추가 지연이라고 명시된 경우에만 더한다.
    if not follow and baggage and (arrival or margin) and re.search(r"항공편|비행기", route):
        combined = re.search(
            r"(?:항공편|비행기)(?:가|이|는|도)?(?:도착이?)?(\d{1,3})분더(?:늦고|늦어지고|지연되고|밀리고)"
            r"[,，]?(?:짐|수하물|캐리어)", route)
        if combined and len(re.findall(r"\d+분", route)) == 2:
            flight_delay = int(combined[1])
            route = route[combined.end():]
        elif re.search(r"합쳐서|합해서|다합쳐", route) and len(re.findall(r"\d+분", route)) == 1:
            baggage = False
        elif len(re.findall(r"\d+분", route)) > 1:
            return {**out, "reply": "항공편이 기존 예상보다 몇 분 더 늦어지나요? 짐 찾는 시간은 총 시간인지 추가 시간인지 알려 주세요."}
    total = None
    if withdraw:
        delay, affected, baggage = 0, None, False
    elif correction:
        if correction[1]:
            total = int(correction[2])
        else:
            delay = int(correction[3])
    elif not follow and (arrival or margin) and re.search(r"\d+(?:분|시간)", route):
        extra = re.search(r"(\d{1,3})분(?:더걸리면|더늦으면|늦게오면|지연되면|늦게나오면)", route)
        whole = baggage and re.search(r"(?:총|전체)(\d{1,3})분(?:걸리면|이면|소요되면)", route)
        if (len(re.findall(r"\d+분", route)) != 1
                or re.search(r"시간반|\d시간|지금부터|앞으로|이미|[-.]\d|사이에", route)
                or not (whole or extra) or (extra and re.search(r"총|전체", route))):
            return {**out, "reply": "기존 예상보다 몇 분 더 늦어지는지 알려 주세요. 추가 지연을 기준으로 계산할게요."}
        if whole:
            total = int(whole[1])
        else:
            delay = int(extra[1])
            if not baggage and not re.search(r"항공편|비행기", route):
                if len(modes) != 1:
                    return {**out, "reply": "어떤 이동 수단이 늦어지는지 알려 주세요."}
                affected = modes[0]
    if total is not None:
        flights = schedule._plan_flights(s["state"])
        checked = s["state"].traveler.get("checked_bag")
        field = "baggage_min_checked" if checked else "baggage_min_none"
        base = getattr(flights[0], field, None) if len(flights) == 1 and checked is not None else None
        if base is None:
            return {**out, "reply": "기존 수하물 예상 시간이 없어 추가 지연을 계산할 수 없어요. 항공편과 위탁 여부를 확인해 주세요."}
        delay = total - base
    out["_travel_info"] = (proposal.proposal_id, scope, tuple(dict.fromkeys(modes)), (delay, affected),
                           baggage, _version(s["state"]), flight_delay)
    if scope == "other":
        return {**out, "reply": "현재 이동 제안은 숙소까지의 경로예요. 다른 목적지까지의 이동 시간과 비용은 확인이 필요해요."}
    if scope == "meeting":
        return {**out, "reply": "현재 이동 제안은 숙소까지의 예상 시간이에요. 약속 장소까지 걸리는 시간은 따로 확인해야 해요."}
    if scope == "reverse":
        return {**out, "reply": "현재 제안은 공항에서 숙소로 가는 경로예요. 반대 방향은 별도 이동 정보가 필요해요."}
    if scope == "via":
        return {**out, "reply": "현재 이동 제안은 공항에서 숙소로 바로 가는 기준이에요. "
                "경유하려면 들를 장소와 그곳에서 출발할 시각을 확인해야 해요. 어디에 몇 시까지 계실 예정인가요?"}
    return {**out, "reply": _lodging_reply(s, choices, modes, show_margin=bool(margin or arrival or follow),
                                           flight_delay=flight_delay, delay=delay, affected=affected,
                                           total=total, base=base if total is not None else None,
                                           withdraw=bool(withdraw), last_train="막차" in t)}


def _answer(message):
    return {"reply": message, "card": None, "action": None, "by": "rules", "llm_calls": 0,
            "intent": {"kind": "pick"}}


def transport_options(s, *, cheaper_only=False):
    """문장 해석 없이 이동 대안 카드를 만든다('이동 대안 보여줘'/'더 싼 건?'와 같다). 세션은 바꾸지 않는다.

    카드 저장용 후보 id는 reply 경로와 같이 out["_choice_ids"]로 돌려주고 api가 attach로 저장한다.
    """
    return _choose(s, "cheaper" if cheaper_only else "list")


def reply(s, text):
    if info := _travel_info(s, text):
        return info
    query = travel_query.parse(text)
    if query is None:
        return None
    if isinstance(query, int) and s.get("chat_options"):
        # 일정 충돌 후보의 순서와 이동 대안의 순서가 섞이지 않게 한다.
        picked = chat.pick_option(f"{query}번", s["chat_options"])
        result = {**_answer(picked["reply"]), **picked} if picked else _answer(
            f"앞서 보여 드린 일정 후보는 {len(s['chat_options'])}개예요.")
        if not result["card"]:
            result["_retry_schedule"] = True
        return result
    if query == "clarify":
        return _answer("어떤 후보를 원하시나요? 선택할 번호나 이동 수단을 하나만 알려 주세요.")
    return _choose(s, query)


def _choose(s, query):
    state = s["state"]
    proposal, choices = _options(s)
    if isinstance(query, int) and not proposal:
        return _answer("선택할 후보가 없어요. 원래 요청을 다시 보내 최신 후보를 확인해 주세요.")
    if not proposal:
        return _answer("지금 비교할 수 있는 이동 제안이 없어요. 최신 일정과 대기 중인 제안을 확인해 주세요.")
    selected = proposal.alternative_id
    if query != "list":
        last = s["chat"][-1].get("card") if s["chat"] else None
        retry_at, retry_id = s.get("travel_retry", (None, None))
        key = retry_id if retry_at == len(s["chat"]) else last and last["card_id"]
        previous = s["cards"].get(key)
        if (not previous or "_choice_ids" not in previous or (not previous["_choice_ids"] and query != "cheaper")
                or not _matches(s, previous, proposal, choices)):
            return _answer("원래 요청을 다시 보내 최신 후보를 확인해 주세요. 이동편은 ‘이동 대안 보여줘’로 비교할 수 있어요.")
        ids = previous["_choice_ids"]
        by_id = {a["id"]: a for a in choices}
        if not set(ids) <= by_id.keys():
            return _answer("이동 조건이 바뀌었어요. 최신 대안을 다시 확인해 주세요.")
        if query == "cheaper":
            reference = previous["action"].get("chosen_instead", selected)
            choices = [a for a in choices if a["cost"] < by_id[reference]["cost"]]
            if not choices:
                return _answer("지금 조건에 맞는 이동 대안 중 더 저렴한 후보는 없어요.")
            choices.sort(key=lambda a: a["cost"])
            selected = choices[0]["id"]
        else:
            if query > len(ids):
                return {**_answer(f"앞서 보여 드린 이동 후보는 {len(ids)}개예요. 번호를 다시 확인해 주세요."),
                        "_retry_card": key}
            selected = ids[query - 1]
            choices = [by_id[key] for key in ids]

    result = chat.respond(chat.Intent(kind="approve", alternative_id=selected), state)
    card = result["card"]
    if not card:
        return _answer(result["reply"])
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
    return {**_answer(card["text"]), "card": card, "_choice_ids": [a["id"] for a in choices]}
