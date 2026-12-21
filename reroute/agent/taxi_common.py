"""루티의 편도 택시 견적 카드와 공통 표시."""

from zoneinfo import ZoneInfo

from reroute.tools.timeutil import as_utc

ACTION = "airport_taxi"


def _answer(text, *, button=None, choices=None, **context):
    card = None
    if button or choices or context.get("input_route"):
        card = {"text": text, "action": {"type": ACTION}, "_context": context,
                "buttons": [button, "취소"] if button else [], "choices": choices or []}
    return {"reply": text, "card": card, "action": None, "llm_calls": 0, "options": []}


def _local(state, value):
    return as_utc(value).astimezone(ZoneInfo(state.tz))


def _summary(state, e):
    depart = _local(state, e.depart)
    arrive = _local(state, e.arrive)
    checked = _local(state, e.checked_at)
    basis = "출발 시각 교통 예측" if e.traffic_basis == "forecast" else "조회 당시 교통 기준"
    return (f"약 {e.minutes}분 · 편도 {e.cost:,}원 예상\n"
            f"{depart:%m/%d %H:%M} 출발 → {arrive:%m/%d %H:%M} 도착 예상\n"
            f"택시비 {e.taxi:,}원 + 통행료 {e.toll:,}원\n"
            f"카카오모빌리티 · {checked:%m/%d %H:%M} 조회 · {basis}")
