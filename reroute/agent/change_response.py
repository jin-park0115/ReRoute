"""#354 여러 출처의 변경을 함께 검토한다. 모델에는 분류와 선택 번호만 보낸다."""
import json
import re
from dataclasses import asdict, dataclass
from typing import Literal
from zoneinfo import ZoneInfo

from langchain.agents.middleware import wrap_tool_call
from langchain_core.tools import StructuredTool
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, Field

from reroute.agent import agent, gmail_priority, indoor_chat, routie
from reroute.pipeline import slack_cards
from reroute.tools import calc, schedule, weather
from reroute.tools.timeutil import as_utc, parse_aware

MAX_CALLS = 5
MAX_SIGNALS = 12
_ACTIONS = {
    "verify": "최신 정보를 먼저 확인해 주세요.",
    "airline": "항공사에 운항 여부와 대체편을 확인해 주세요.",
    "contact": "예약처나 동행자에게 시간 조정을 문의해 보세요.",
    "booking": "예약 변경 카드에서 기존 예약과 회신 내용을 비교해 주세요.",
    "agreement": "Slack 합의 카드에서 변경 시각과 다른 일정에 미칠 영향을 확인해 주세요.",
    "pause": "외부 이동을 보류하고 공식 기상 정보를 확인해 주세요.",
    "indoor": "루티에게 실내 대안을 요청해 보세요.",
    "time": "루티에게 시간 변경을 요청해 보세요.",
    "transport": "이동 방법 선택에서 도착 시각과 추가 비용을 비교해 주세요.",
}


@dataclass(frozen=True)
class Signal:
    kind: str
    reason: str  # 근거 문구와 대상 ID는 화면과 서버에서만 쓴다.
    target: str
    choices: tuple[str, ...]
    essential: bool = False
    days: tuple[str, str] | None = None  # 현지 날짜 범위는 서버에서만 비교한다.


def _days(state, *stamps):
    zone = ZoneInfo(state.tz)
    dates = [parse_aware(t).astimezone(zone).date().isoformat() for t in stamps if t]
    return (min(dates), max(dates)) if dates else None


def _overlap(left, right):
    if not left.days or not right.days:
        return True  # 날짜를 모르면 이동 보류를 유지한다.
    return left.days[0] <= right.days[1] and right.days[0] <= left.days[1]


def _arrivals(s, items, now):
    """검증된 항공 공지 중 같은 편의 마지막 유효 소식만 보고 현재 일정과 다시 대조한다."""
    state = s["state"]
    now = as_utc(now)
    seen = set()
    for step in reversed(s["steps"]):
        news = step.get("news")
        if not news or step["decision"] == "silent_duplicate":
            continue
        matches = [i for i in items.values() if i.type == "flight" and
                   (i.id == news["flight_id"] if news.get("flight_id") else
                    news.get("flight") and getattr(i, "flight", None) == news["flight"])]
        if len(matches) != 1 or matches[0].id in seen:
            continue
        flight = matches[0]
        seen.add(flight.id)
        days = _days(state, getattr(flight, "depart", None), getattr(flight, "arrive", None))
        if news.get("cancelled") or flight.id in s.get("cancelled_arrivals", ()):
            yield Signal("cancelled", "항공편 결항", flight.id, ("airline",), days=days)
            continue
        if news.get("unclear") or flight.id in getattr(s.get("gmail_chains"), "unclear", ()):
            yield Signal("unclear", "도착 시각 확인 필요", flight.id, ("verify",), days=days)
            continue
        if not news.get("after") or not getattr(flight, "arrive", None):
            continue
        zone = ZoneInfo(state.tz)
        booked = parse_aware(flight.arrive).astimezone(zone)
        after = parse_aware(news["after"]).astimezone(zone)
        if after <= booked:
            continue
        impact = calc.impact_for_flight(state, flight, after)
        targets = gmail_priority._targets(state, flight, booked)
        arriving = as_utc(after) >= now
        needs_transfer = arriving
        for item in items.values():
            if item.id not in targets or item.type not in gmail_priority._FIELDS or item.id == flight.id:
                continue
            field, label = gmail_priority._FIELDS[item.type]
            stamp = getattr(item, field, None)
            if not stamp:
                continue
            at = parse_aware(stamp).astimezone(zone)
            # 도착 전에는 이미 지난 약속도 알려야 한다. 두 시각이 모두 지나면 제외한다.
            if not arriving and as_utc(at) < now:
                continue
            if at.date() == after.date() or item.id in impact.at_risk:
                needs_transfer = True
            missed = booked <= at < after
            if missed or item.id in impact.at_risk:
                impact_text = "맞추기 어려워요" if missed else "늦을 수 있어요"
                yield Signal("risk_" + item.type,
                             f"{after:%m/%d %H:%M} 도착 예정 · {at:%H:%M} {label}에 {impact_text}",
                             item.id, ("contact", "verify"), item.id in state.traveler.get("must_keep", []))
        if needs_transfer and (impact.transfer_time_unknown or calc.exit_unknown(impact)):
            yield Signal("transfer", f"{after:%H:%M} 도착 후 이동 시간 미확인", flight.id, ("verify",))


def _weather(s, items, now):
    state = s["state"]
    # 시각 변경 시 모든 항공편의 도착을 기준으로 영향 계산을 다시 한다.
    can_recalculate = all(getattr(i, "arrive", None) for i in items.values() if i.type == "flight")
    for item in items.values():
        if (not getattr(item, "at", None) or not (getattr(item, "outdoor", False) or getattr(item, "weather_area", None))
                or indoor_chat._end(item) <= now):
            continue
        notice = indoor_chat._notice(state, item)
        note, blocked = weather.option_check(state, item, parse_aware(item.at), now)
        if blocked:
            yield Signal("restricted", f"{item.display_name} · {note}", item.id, ("pause",),
                         days=_days(state, item.at, indoor_chat._end(item)))
            continue
        advice = s.get("rain_advice", {}).get(item.id)
        if not (notice and item.id in notice.get("weather_items", ()) and advice and note
                and notice["source_record_id"] == advice["source_record_id"]
                and as_utc(advice["start"]) == as_utc(item.at) and as_utc(item.at) > now):
            continue
        choices = ["verify", "indoor"]
        at = advice.get("suggested_start")
        if at and can_recalculate and not notice.get("hazard") and as_utc(at) > now:
            trial = schedule.edit_item(state, item.id, {"at": at}, now)
            if (trial.ok and not trial.conflicts and item.id not in trial.at_risk
                    and not weather.option_check(state, item, parse_aware(at), now)[1]):
                choices.append("time")
                note += f" · {at[11:16]} 후보"
        yield Signal("weather", f"{item.display_name} · {note}", item.id, tuple(choices),
                     days=_days(state, item.at, indoor_chat._end(item), at if "time" in choices else None))


def collect(s, slack, now):
    """삭제·거절된 카드와 이미 끝난 여행은 제안하지 않는다."""
    if s.get("finished_at"):
        return []
    state = s["state"]
    all_items = {i.id: i for i in state.items}
    items = {key: i for key, i in all_items.items() if i.status != "cancelled"}
    rows = [*_weather(s, items, now), *_arrivals(s, items, now)]
    for cid, suggestion in s.get("booking_suggestions", {}).items():
        if cid not in s.get("cards", {}) or not suggestion.needs_card:
            continue
        item = (all_items if suggestion.action == "restore" else items).get(suggestion.item_id)
        if suggestion.revision is not None and (not item or item.revision != suggestion.revision):
            continue
        kind = "vendor" if suggestion.notice and suggestion.notice.source == "vendor_reply" else "booking"
        source = "업체 회신" if kind == "vendor" else "예약 메일"
        label = "복원 확인" if suggestion.action == "restore" else "변경 확인"
        rows.append(Signal(kind, f"{source} · {item.display_name if item else '예약'} {label}",
                           suggestion.item_id or cid, ("booking", "verify")))
    for item in items.values():
        status = getattr(item, "vendor_status", None)
        if status in ("declined", "timeout"):
            reason = "거절" if status == "declined" else "기한 내 답변 없음"
            rows.append(Signal("vendor_unavailable", f"{item.display_name} · 업체 {reason}", item.id, ("contact",)))
    for n in (slack or {}).get("notices", []):
        if n.get("resolution") or n.get("phase") != "confirmed" or not n.get("card"):
            continue
        cid = n["card"]["card_id"]
        rows.append(Signal("slack", f"Slack 합의 · {n['title']} · {n['summary']}",
                           slack_cards.pending_item(s, cid) or cid, ("agreement", "verify")))
    for proposal in state.proposals:
        if proposal.status != "pending_approval":
            continue
        for step in s["steps"]:
            shown = step["shown"]
            if shown.get("proposal_id") != proposal.proposal_id:
                continue
            option = next((a for a in shown.get("alternatives", [])
                           if a.get("pass") and a.get("id") == proposal.alternative_id), None)
            if not option:
                continue
            start = option.get("depart") or (step.get("news") or {}).get("after")
            rows.append(Signal("pending", f"승인 대기 중인 이동 대안 · {option['cost']:,}원 · 환승 {option['transfers']}회",
                               proposal.proposal_id, ("transport", "verify"),
                               days=_days(state, start, option.get("arrive"))))
            break
    return list(dict.fromkeys(rows))


def fingerprint(s, rows):
    state = s["state"]
    return gmail_priority.fingerprint({
        "trip": s.get("instance_id", state.trip_id),
        "rows": [asdict(row) for row in rows],
        "items": [(i.id, i.status, i.revision) for i in state.items],
        "options": state.traveler,
        # 기존 카드에 취소 메일이 합쳐져도 ID는 그대로다. 내용은 서버에서 해시에만 사용한다.
        "bookings": {cid: json.dumps(asdict(card), sort_keys=True, default=str)
                     for cid, card in s.get("booking_suggestions", {}).items()},
        "slack": sorted(s.get("slack_pending", {}).values()),
        "proposals": [(p.proposal_id, p.status) for p in state.proposals],
    })


class Pick(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    number: int = Field(ge=1, le=MAX_SIGNALS)
    # 길이 제한을 두면 모델이 설명을 덧붙였을 때 맞는 선택까지 버려진다(gmail_priority에서 실측)
    evidence: str = Field(description="inspect_options가 준 evidence 문자열만 그대로. 이유나 설명은 쓰지 않는다")
    action: Literal[tuple(_ACTIONS)]


class ResponsePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    picks: list[Pick] = Field(max_length=MAX_SIGNALS)


_PROMPT = """여행 변경에 어떻게 대응할지 우선순위대로 한 묶음으로 제안한다.
read_changes로 전체 변경 종류와 필수 일정을 확인한다. 필요에 따라 inspect_options로 각 번호의
허용 조치를 조사한다. 선택하는 번호는 반드시 직접 조사하고 evidence와 action을 그대로 쓴다.
pause_first가 참인 제한은 모두 맨 앞에서 pause로 보류한다. 같은 group의 일정은 조치를 하나만 고른다.
시간 충돌이 있는 예약과 필수 일정을 우선한다. 예약 변경이나 발송은 하지 않는다.
ResponsePlan의 picks에 우선할 서로 다른 번호와 조치를 담는다. 근거가 부족하면 빈 목록으로 보류한다."""


@wrap_tool_call
def _only_review_tools(request, handler):
    """도구 목록에 없어도 모델이 임의로 생성한 task·파일 호출은 실행하지 않는다."""
    if request.tool_call["name"] not in {"read_changes", "inspect_options"}:
        raise RuntimeError("검토에 허용되지 않은 도구예요.")
    return handler(request)


def run(rows, limit=None, reserve=None):
    """모델은 순서와 확인할 대안을 고른다. 자유 문장이나 모델이 만든 근거는 표시하지 않는다."""
    result = {"status": "hold", "calls": 0, "actions": [], "tools": []}
    if not rows or len(rows) > MAX_SIGNALS or limit is None:  # 캐시 전용은 재시도하지 않는다.
        return result
    if limit < 2:
        return {**result, "status": "retry"}

    def reserve_call():
        if reserve():
            return True
        result["status"] = "retry"
        return False

    inspected = set()
    restrictions = [r for r in rows if r.kind == "restricted"]
    blockers = restrictions + [r for r in rows if r.kind in ("unclear", "cancelled")]
    travel = [r for r in rows if r.kind in ("pending", "weather")]
    required = {n for n, r in enumerate(rows, 1) if r.kind == "restricted"
                and (not travel or any(_overlap(r, other) for other in travel))}

    targets = list(dict.fromkeys(r.target for r in rows))

    def read_changes() -> list:
        """변경 번호와 종류, 필수 여부를 확인한다."""
        return [{"number": i, "kind": row.kind, "essential": row.essential, "group": targets.index(row.target) + 1,
                 "pause_first": i in required}
                for i, row in enumerate(rows, 1)]

    def option(n):
        row = rows[n - 1]
        blocked = any(_overlap(row, risk) for risk in blockers)
        forbidden = {"time", "indoor", "transport"} if blocked else set()
        if any(r.target == row.target and r.kind in ("slack", "booking", "vendor") for r in rows):
            forbidden.update(("time", "indoor", "contact"))
        return {"number": n, "evidence": f"{n}-{row.kind}", "actions": [a for a in row.choices if a not in forbidden]}

    def inspect_options(numbers: list[int]) -> list:
        """확인이 필요한 번호들의 근거와 허용 조치를 비교한다."""
        options = []
        for n in dict.fromkeys(numbers):
            if 1 <= n <= len(rows):
                options.append(option(n))
                inspected.add(n)
        return options

    tools = [StructuredTool.from_function(fn) for fn in (read_changes, inspect_options)]
    counter = agent._CallCounter()
    try:
        with tracing_context(enabled=False):
            model = agent.make_model("replay", cache=False, timeout=8, max_retries=0)
            allowed = {t.name for t in tools} | {ResponsePlan.__name__}
            graph = agent.build_agent(tools, response_format=ResponsePlan, model=model,
                                      system_prompt=_PROMPT, max_calls=min(limit, MAX_CALLS),
                                      reserve=reserve_call if reserve else None,
                                      extra_middleware=(routie._tool_filter(allowed), _only_review_tools))
            output = graph.invoke({"messages": [{"role": "user", "content": "이번 여행의 대응 순서를 검토해 주세요."}]},
                                  config={"callbacks": [counter]})
        result["tools"] = [m.name for m in output["messages"] if m.type == "tool"
                           and m.name in {"read_changes", "inspect_options"} and getattr(m, "status", "success") == "success"]
        plan = output.get("structured_response")
        # 유효하지 않은 답과 검토당 상한은 보류한다. 하루 잔여량 때문에 중단된 경우만 다시 연다.
        if plan is None and counter.n == limit < MAX_CALLS:
            result["status"] = "retry"
        if not isinstance(plan, ResponsePlan) or not plan.picks or len(set(result["tools"])) != 2:
            return result
        verified = []
        selected = set()
        holds = required.copy()
        for pick in plan.picks:
            if pick.number not in inspected or (holds and pick.number not in holds):
                return result
            target = rows[pick.number - 1].target
            allowed = option(pick.number)
            quoted = re.findall(r"\d+-\w+", pick.evidence, re.ASCII)  # '1-slack'이 '11-slack'에 맞지 않게 통째로 비교
            if target in selected or allowed["evidence"] not in quoted or pick.action not in allowed["actions"]:
                return result
            selected.add(target)
            holds.discard(pick.number)
            verified.append((pick.number, pick.action))
        if holds:
            return result
        result.update(status="ready", actions=verified)
    except agent.provider_errors():
        result["status"] = "retry"
    except (agent.StructuredOutputError, ValueError, RuntimeError, StopIteration):
        pass
    finally:
        result["calls"] = counter.n
    return result


def view(s, rows):
    key = fingerprint(s, rows)
    saved = s.get("change_response", {})
    plan = saved if saved.get("key") == key else {}
    status = plan.get("status", "available")
    actions = dict(plan.get("actions", ()))
    order = list(dict.fromkeys([*actions, *range(1, len(rows) + 1)]))
    return {"key": key, "status": status, "entries": [
        {"reason": rows[n - 1].reason, "action": _ACTIONS.get(actions.get(n))}
        for n in order
    ]}
