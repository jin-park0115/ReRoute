"""개인 Gmail 변경 판정. 메일·여행 원문과 분리한 읽기 도구로 우선할 조치를 선택한다."""
import hashlib
import json
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from langchain_core.tools import StructuredTool
from langsmith import tracing_context
from pydantic import BaseModel, Field

from reroute.agent import agent
from reroute.tools import calc
from reroute.tools.flight_match import resolve_flight
from reroute.tools.timeutil import as_utc, parse_aware

MAX_CALLS = 5
PROMPT = """항공편 변경을 받은 여행자가 지금 먼저 할 일 하나를 결정한다.
read_email로 변경 근거, get_trip_state로 예약과 선호, check_options로 가능한 조치를 반드시 직접 확인한다.
미룰 수 없는 일정, 시간 여유와 확정된 충돌을 우선한다. 모르는 이동시간을 가정하지 않는다.
결항은 항공사 확인이 필요하며 예약 취소나 변경을 실행하지 않는다.
FlightPriority로 선택한 번호와 읽은 evidence를 정확히 반환한다. 선택 근거가 부족하면 번호 0으로 보류한다."""
_SHORT_GAP = timedelta(minutes=15)  # 이동 시간 미확정 때 확인 안내만 한다. 지각 판정에는 쓰지 않는다.
_FIELDS = {"rental": ("pickup_at", "렌터카 인수"), "hotel": ("checkin_until", "숙소 체크인 마감"),
           "ticket": ("at", "입장권"),
           "appointment": ("at", "약속"), "flight": ("depart", "연결편 출발")}
_GUIDE = {"rental": "렌터카 업체에 인수 시간 변경이 가능한지 먼저 문의하세요.",
          "hotel": "숙소에 늦은 체크인이 가능한지 먼저 문의하세요.",
          "appointment": "동행자에게 약속 시간 조정을 먼저 요청하세요.",
          "ticket": "예매처에 입장 시간 변경이 가능한지 먼저 문의하세요.",
          "flight": "항공사에 연결편 변경이 가능한지 먼저 문의하세요."}


class FlightPriority(BaseModel):
    choice: int = Field(ge=0)
    # 길이 제한을 두면 모델이 설명을 덧붙였을 때 맞는 선택까지 버려진다(실측). 글은 화면에 쓰지 않고 근거 확인에만 쓴다
    evidence: str = Field(description="read_email이 준 evidence 문자열만 그대로. 이유나 설명은 쓰지 않는다")


def evidence(event):
    """제목·예약번호·서명과 다른 시각은 모델에 보내지 않는다."""
    body = getattr(event, "body", "") or ""
    if event.type == "flight_cancelled":
        match = re.search(r"결항|운항\s*(?:이\s*)?취소|cancell?ed", body, re.IGNORECASE)
        return match.group() if match else ""
    if event.before and event.after:
        zone = ZoneInfo(event.tz)
        for m in re.finditer(r"(?<!\d)(\d{1,2}:\d{2})\s*(?:에서|to)\s*(\d{1,2}:\d{2})", body, re.IGNORECASE):
            if all(t.astimezone(zone).strftime("%H:%M") == s.zfill(5)
                   for t, s in zip((event.before, event.after), m.groups())):
                return m.group()
        # 표 형식은 파서가 확인한 두 시각만 재구성한다. 다른 열의 정보는 제외한다.
        if re.search(r"변경\s*전|기존", body) and re.search(r"변경\s*후|변경된?\s*시각", body):
            times = [t.astimezone(zone).strftime("%H:%M") for t in (event.before, event.after)]
            if all(t in [v.zfill(5) for v in re.findall(r"(?<!\d)\d{1,2}:\d{2}", body)] for t in times):
                return "에서 ".join(times)
    return ""


def _targets(state, flight, arrival):
    """다른 날의 귀국편 때문에 당일 일정이 빠지지 않도록 도착일별로 구분한다."""
    flights = {i.id for i in state.items if i.type == "flight"}
    # 개인 메일로 만든 여행은 이동 구간이 없다. 당일 항공편이 하나면 시간으로 연결한다.
    for other in state.items:
        if other.id not in flights or other.id == flight.id or other.status == "cancelled":
            continue
        times = (getattr(other, "depart", None), getattr(other, "arrive", None))
        if not any(times) or any(t and parse_aware(t).astimezone(arrival.tzinfo).date() == arrival.date()
                                 for t in times):
            break
    else:
        return {item.id for item in state.items if item.type != "flight"}

    # 개인 Gmail처럼 이동 구간이 없으면 _stops가 예약 도착부터 다음 편 출발까지로 한정한다.
    if not state.legs:
        return {item.id for item in state.items}

    # 같은 날 여러 편이 있으면 연결된 구간만 따라가고, 다음 편 너머로는 넘어가지 않는다.
    links = {}
    for leg in state.legs:
        links.setdefault(leg["from"], []).append(leg["to"])
    targets, pending = {flight.id}, [flight.id]
    while pending:
        for dest in links.get(pending.pop(), []):
            if dest not in targets:
                targets.add(dest)
                if dest not in flights:
                    pending.append(dest)
    return targets


def _stops(state, flight, arrival, after, *, overnight_hotel=False):
    """모델 후보와 화면이 같은 운항일·연결 구간의 예약만 보도록 한다."""
    targets = _targets(state, flight, arrival)
    # 자정을 넘긴 지연도 새 도착 직후까지 본다. 다음 항공편 너머의 일정은 섞지 않는다.
    end = as_utc(after) + _SHORT_GAP if after else None
    departures = (parse_aware(i.depart) for i in state.items if i.type == "flight" and i.id != flight.id
                  and i.status != "cancelled" and getattr(i, "depart", None))
    next_depart = min((t for t in departures if t > arrival), default=None)
    for item in state.items:
        if item.id == flight.id or item.id not in targets or item.status == "cancelled" or item.type not in _FIELDS:
            continue
        field, _ = _FIELDS[item.type]
        if stamp := getattr(item, field, None):
            at = parse_aware(stamp).astimezone(arrival.tzinfo)
            if as_utc(at) < as_utc(arrival) or (next_depart and at > next_depart):
                continue
            # 숙소 변경 카드에서는 다음 날 새벽 마감도 전날 도착편과 연결한다.
            overnight = (overnight_hotel and item.type == "hotel" and at.hour < 6
                         and at.date() == arrival.date() + timedelta(days=1))
            if at.date() == arrival.date() or (end and at <= end) or overnight:
                yield item, stamp, at


def related(state, news, item_id, *, overnight_hotel=False):
    """경고가 없는 일정도 같은 도착편의 검토 범위에 속하는지 확인한다."""
    flight = next((i for i in state.items if i.type == "flight" and i.id == news.get("flight_id")), None)
    if not flight or not getattr(flight, "arrive", None):
        return False
    arrival = parse_aware(flight.arrive).astimezone(ZoneInfo(state.tz))
    after = parse_aware(news["after"]) if news.get("after") else None
    return any(item.id == item_id for item, _, _ in _stops(state, flight, arrival, after, overnight_hotel=overnight_hotel))


def warnings(state, flight, news):
    """도착만으로 알 수 있는 영향과 이동 시간이 필요한 판단을 구분한다."""
    arrival = parse_aware(flight.arrive).astimezone(ZoneInfo(state.tz))
    after = parse_aware(news["after"]) if news.get("after") else None
    if not news.get("cancelled") and (not after or as_utc(after) <= as_utc(arrival)):
        return {}
    result = {}
    updated_risks = None
    for item, _, at in _stops(state, flight, arrival, after):
        if news.get("cancelled"):
            result[item.id] = "결항 · 예약 확인"
        elif as_utc(after) > as_utc(at):
            result[item.id] = {"hotel": "체크인 마감 초과", "rental": "픽업 시각 초과",
                               "ticket": "입장 시각 초과", "flight": "연결편 출발 시각 초과"}.get(item.type, "약속 시각 초과")
        else:
            # 이전 지연 당시의 위험은 변경 전 픽업 기준일 수 있다. 확정 시각과 현재 이동 조건으로 다시 본다.
            risks = news["at_risk"]
            if calc.confirmed_pickup(item):
                if updated_risks is None:
                    updated_risks = calc.impact_for_flight(state, flight, after).at_risk
                risks = updated_risks
            if item.id in risks:
                result[item.id] = "조정 필요"
            elif as_utc(after) == as_utc(at):
                result[item.id] = "도착과 동시 · 이동 확인"
            elif news.get("unknown"):
                gap = as_utc(at) - as_utc(after)
                label = {"hotel": "마감", "appointment": "약속", "ticket": "입장",
                         "rental": "픽업", "flight": "연결편 출발"}.get(item.type)
                if label and (item.type == "hotel" or gap <= _SHORT_GAP):
                    result[item.id] = f"{label}까지 {int(gap.total_seconds() // 60)}분 · 이동 확인"
    return result


def inputs(event, state, gate):
    """시간이 불명확하면 도착 자체가 마감을 넘긴 경우만 충돌로 본다."""
    if (event.source != "email" or not event.sender_verified or not event.before
            or event.type not in ("flight_arrival_changed", "flight_cancelled")):
        return
    cancelled = event.type == "flight_cancelled"
    if not gate["pass"] and not (gate["decision"] == "hold" and (
            cancelled or gate["reason"] == "공항 수하물 소요 시간 확인 필요")):
        return
    flight = resolve_flight(state, event)
    proof = evidence(event)
    if not flight or not proof:
        return
    zone = ZoneInfo(state.tz)
    arrival = parse_aware(flight.arrive).astimezone(zone)
    # 정정 공지의 변경 전 시각은 직전 공지 기준이다. 남은 지연은 예약 시각으로 판단한다.
    if not cancelled and (not event.after or event.after <= arrival):
        return
    rows, subjects = [], [flight.id, flight.arrive]
    for item, stamp, at in _stops(state, flight, arrival, event.after):
        subjects.append((item.id, stamp))
        rows.append({"kind": item.type, "time": at.strftime("%H:%M" if at.date() == arrival.date() else "%m/%d %H:%M"),
                     "essential": item.id in state.traveler.get("must_keep", []),
                     "missed": bool(not cancelled and as_utc(event.after) > as_utc(at))})
    options = [i for i, row in enumerate(rows, 1) if row["missed"] or cancelled]
    if not options:
        # 조정할 일정이 없으면 모델 호출 없이 확인 방법만 안내한다.
        rows = [{"kind": "verify", "time": None, "essential": False, "missed": False}]
        options = [1]
    return {"local_subjects": subjects, "notice": {"type": event.type, "evidence": proof}, "schedule": rows, "options": options,
            "checked_bag": state.traveler.get("checked_bag"), "buffer_min": state.traveler.get("buffer_min")}


def fingerprint(context):
    return hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()


def verification(context):
    """시간 충돌이 확정된 후보가 없으면 재확인 안내만 남긴다."""
    if context["schedule"][0]["kind"] == "verify":
        return {"context": fingerprint(context), "choice": 1, "tools": [], "calls": 0, "status": "verify"}


def run(context, limit):
    """모델의 자유 텍스트는 사용하지 않는다. 도구 실행과 인용·후보 번호를 모두 확인한다."""
    def read_email() -> dict:
        """항공사 메일의 확인된 변경 종류와 근거 구간을 읽는다."""
        return context["notice"]

    def get_trip_state() -> dict:
        """일정의 종류·시각·필수 여부와 수하물·여유 시간 설정을 확인한다. 번호는 1부터 시작한다."""
        return {k: context[k] for k in ("schedule", "checked_bag", "buffer_min")}

    def check_options() -> list:
        """조정 문의 또는 재확인이 필요한 일정 번호를 확인한다. verify는 추가 확인이다."""
        return context["options"]

    tools = [StructuredTool.from_function(f) for f in (read_email, get_trip_state, check_options)]
    counter = agent._CallCounter()
    plan = {"context": fingerprint(context), "choice": 0, "tools": [], "calls": 0, "status": "failed"}
    if limit < 2:
        return {**plan, "status": "budget"}
    try:
        with tracing_context(enabled=False):
            model = agent.make_model("replay", cache=False, timeout=8, max_retries=0)
            graph = agent.build_agent(tools, response_format=FlightPriority, system_prompt=PROMPT,
                                      model=model, max_calls=limit)
            result = graph.invoke({"messages": [{"role": "user", "content": "이 변경에 어떤 대응을 우선할까요?"}]},
                                  config={"callbacks": [counter]})
        names = {t.name for t in tools}
        plan["tools"] = [m.name for m in result["messages"] if m.type == "tool" and m.name in names
                         and getattr(m, "status", "success") == "success"]
        answer = result.get("structured_response")
        if (not names.issubset(plan["tools"]) or not isinstance(answer, FlightPriority)
                or context["notice"]["evidence"] not in answer.evidence
                or answer.choice not in [0, *context["options"]]):
            plan["status"] = "unverified"
        else:
            plan.update(choice=answer.choice, status="chosen" if answer.choice else "hold")
    except (agent.StructuredOutputError, ValueError, RuntimeError, StopIteration, TimeoutError, *agent.provider_errors()) as exc:
        plan["error"] = type(exc).__name__  # 원인 확인용. 메시지에는 요청 내용이 섞일 수 있어 종류만 남긴다
    plan["calls"] = counter.n
    return plan


def _missed(context, skip=0):
    """새 도착 시각(또는 결항)으로 이미 지나는 일정. 코드가 계산한 사실이라 모델 없이도 보여 준다."""
    rows = context["schedule"]
    return sorted((rows[i - 1] for i in context["options"] if i != skip and rows[i - 1]["kind"] != "verify"),
                  key=lambda r: (" " in r["time"], r["time"]))


def advice(context, plan):
    """plan이 없거나 모델이 정하지 못해도 지나는 일정과 문의처는 코드로 알린다. 무엇을 먼저 할지는 모델이 정한 때만 말한다."""
    if not context or (plan and plan["context"] != fingerprint(context)):
        return "일정이 달라져 이전 판단을 보류했어요. 최신 일정을 확인하세요."
    cancelled = context["notice"]["type"] == "flight_cancelled"
    if not plan or plan["status"] not in ("chosen", "verify") or plan["choice"] not in context["options"]:
        if missed := _missed(context):
            head = "결항으로 다시 확인할 일정" if cancelled else "새 도착 시각 전에 이미 시작되거나 마감되는 일정"
            return f"{head}: " + " · ".join(f"{r['time']} {_FIELDS[r['kind']][1]}({_GUIDE[r['kind']]})" for r in missed)
        if context["schedule"][0]["kind"] != "verify":
            return "우선 조치를 정하지 못했어요. 항공사 안내와 다음 예약을 확인하세요."
        plan = {**plan, "choice": 1} if plan else {"choice": 1}
    row = context["schedule"][plan["choice"] - 1]
    kind = row["kind"]
    if kind == "verify":
        if cancelled:
            return "항공사에 대체편과 새 도착 시각을 먼저 확인하세요."
        if context["checked_bag"] is True:
            return "이동 가능 여부를 판단하려면 공항에서 짐을 찾고 나오는 시간을 먼저 확인하세요."
        if context["checked_bag"] is None:
            return "위탁 수하물 여부와 공항에서 출발할 수 있는 시각을 먼저 확인하세요."
        return "공항에서 출발할 수 있는 시각과 다음 일정까지의 이동 시간을 먼저 확인하세요."
    prefix = "결항으로 다시 확인할 일정" if cancelled else "도착 전에 이미 시작되거나 마감되는 일정"
    text = f"{prefix}은 {row['time']} {_FIELDS[kind][1]}이에요. {_GUIDE[kind]}"
    if others := _missed(context, skip=plan["choice"]):
        text += " 함께 확인할 일정: " + ", ".join(f"{r['time']} {_FIELDS[r['kind']][1]}" for r in others)
    return text
