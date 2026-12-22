"""여행별 선호 기록. 로그는 TripState에만 보관하고 전역 상태를 두지 않는다."""

from copy import deepcopy
from datetime import datetime
from typing import Any, Literal, get_args

from reroute.gates import channel_filter, trip_plan
from reroute.gates.recheck import source_record
from reroute.pipeline.state import find_proposal, reject
from reroute.tools.place_recommendations import BUDGETS, CATEGORIES, PACES
from reroute.tools.timeutil import as_utc
from reroute.types import TRAVELER_DEFAULTS, Event, Proposal, TripState

Reason = Literal["cost_over", "transfer_inconvenient", "time_mismatch", "custom"]


def get_user_policy(state: TripState) -> dict[str, Any]:
    """기존 traveler 필드를 유지하고 읽기 도구에는 복사본만 노출한다."""
    return deepcopy({**state.traveler, "preferences_log": state.preferences_log})


def preferred_choice(log: list[dict]) -> str | None:
    """같은 사유가 반복된 경우 가장 최근에 직접 선택한 대안을 우선한다."""
    return next((entry["chosen"] for entry in reversed(log)
                 if entry.get("count", 0) >= 2 and entry.get("chosen")), None)


def _validate_rejection(
    state: TripState, proposal: Proposal, reason: Reason, chosen: str | None, at: datetime | None,
) -> str:
    """거절을 적용하기 전에 입력을 검사하고 이벤트 시각을 UTC로 정규화한다."""
    if reason not in get_args(Reason):
        raise ValueError("알 수 없는 거절 사유")
    if chosen is not None and (
        chosen == proposal.alternative_id or not any(a["id"] == chosen for a in state.alternatives)
    ):
        raise ValueError("거절한 제안과 다른 유효한 대안이 필요합니다")

    if at is None:
        raise ValueError("거절 이벤트 시각이 필요합니다")
    return as_utc(at).isoformat()


def log_rejection(
    state: TripState, proposal_id: str, reason: Reason, chosen: str | None = None, at: datetime | None = None,
) -> dict | None:
    """이미 거절 처리된 제안의 선호를 여행별로 한 번만 기록한다."""
    proposal = find_proposal(state, proposal_id)
    if proposal is None or proposal.status != "rejected":
        raise ValueError("이 여행에서 거절된 제안만 기록할 수 있습니다")
    proposal_id = proposal.proposal_id
    if proposal_id in getattr(state, "cleared_preference_ids", []):
        return None
    if any(row.get("proposal_id") == proposal_id for row in state.preferences_log):
        return None

    entry = {
        "proposal_id": proposal_id, "reason": reason, "chosen": chosen,
        "count": 1 + sum(row["reason"] == reason for row in state.preferences_log),
        "at": _validate_rejection(state, proposal, reason, chosen, at),
    }
    state.preferences_log.append(entry)
    return {"preferences_log_added": entry.copy()}


def record_rejection(
    state: TripState, proposal_id: str, reason: Reason, chosen: str | None, at: datetime,
) -> dict | None:
    """기존 호출자는 대기 중인 제안의 거절과 선호 기록을 함께 요청할 수 있다."""
    proposal = find_proposal(state, proposal_id)
    if proposal is not None and proposal.status == "pending_approval":
        _validate_rejection(state, proposal, reason, chosen, at)
        reject(state, proposal_id)
    return log_rejection(state, proposal_id, reason, chosen, at)


def clear_memory(trip_id: str, *, state: TripState) -> int:
    """선호 기억과 동행 채널 감지 목록(#119)을 지운다. 이미 거절한 제안은 다시 승인 대기로 바꾸지 않는다.
    돌려주는 값은 지운 선호 건수. 슬랙 실행의 저장 파일은 python -m reroute.pipeline.slack --forget으로 지운다."""
    if trip_id != state.trip_id:
        raise ValueError("다른 여행의 기억은 지울 수 없습니다")
    count = len(state.preferences_log)
    # 재전송으로 지운 선호가 복원되지 않도록 이미 처리한 제안 ID만 남긴다.
    if count:
        state.cleared_preference_ids = [
            *getattr(state, "cleared_preference_ids", []),
            *(row["proposal_id"] for row in state.preferences_log if "proposal_id" in row),
        ]
    state.preferences_log.clear()
    state._channel_changes.clear()
    trip_plan.bind(state, [])
    channel_filter.forget_context()  # 루티 안내용 앞 대화도 함께 지운다
    return count


# --- 사용자 옵션 (#109) ---------------------------------------------------------------
# 옵션 이름·허용 값을 여기 한곳에 둔다. 설정 화면과 챗봇(#33 "예산 3만 원으로")이 같은 함수로 바꾼다.
# 새 옵션의 기본값은 types.TRAVELER_DEFAULTS(state에 없으면 그 값을 쓴다: 녹화 응답을 깨지 않으려고)
TRANSPORTS = ("taxi", "limousine", "public", "any")
NOTIFY_READY = ("app",)  # 메일·문자는 실제 발송이 없어서 선택지에만 두고 "준비 중"
NOTIFY_ALL = ("app", "email", "sms")
OPTION_NAMES = ("max_extra_cost", "max_transfers", "checked_bag", "heavy_luggage", "must_keep",
                "preferred_transport", "notify_by", "allow_flight_change")


def _check_option(state: TripState, name: str, value: Any) -> str | None:
    """잘못된 값이면 사람이 읽는 이유, 맞으면 None."""
    is_int = isinstance(value, int) and not isinstance(value, bool)
    match name:
        case "max_extra_cost":
            return None if is_int and value >= 0 else "예산은 0원 이상 정수여야 해요"
        case "max_transfers":
            return None if is_int and 0 <= value <= 3 else "환승은 0~3회 중에서 골라 주세요"
        case "checked_bag":
            return None if value in (True, False, None) else "위탁 수하물은 있음·없음·모름 중 하나예요"
        case "heavy_luggage" | "allow_flight_change":
            return None if isinstance(value, bool) else "예 또는 아니오로 골라 주세요"
        case "must_keep":
            ids = {i.id for i in state.items}
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                return "꼭 지킬 일정은 일정 목록에서 골라 주세요"
            missing = [v for v in value if v not in ids]
            return f"이 여행에 없는 일정이에요: {', '.join(missing)}" if missing else None
        case "preferred_transport":
            return None if value in TRANSPORTS else "선호 이동 수단은 택시·리무진·대중교통·상관없음 중 하나예요"
        case "notify_by":
            if value in NOTIFY_READY:
                return None
            return "메일·문자 알림은 준비 중이에요" if value in NOTIFY_ALL else "알림 방식은 앱 알림만 고를 수 있어요"
        # 온보딩 설문(#167)만 쓰는 값. OPTION_NAMES에 넣으면 챗봇 프롬프트와 시연 기록(export_demo)이 바뀌어 여기서만 받는다
        case "decide_style":
            return None if value in ("pick", "compare") else "추천 방식은 골라 주기·직접 비교 중 하나예요"
        case "buffer_min":
            return None if is_int and value in (0, 15, 30) else "여유 시간은 0·15·30분 중 하나예요"
        case "can_drive":
            return None if isinstance(value, bool) else "예 또는 아니오로 골라 주세요"
        # 장소 추천(#297) 취향. 허용 값은 place_recommendations와 같다
        case "place_interests":
            ok = isinstance(value, list) and all(isinstance(v, str) and v in CATEGORIES for v in value) \
                and len(set(value)) == len(value)
            return None if ok else "가고 싶은 곳을 목록에서 중복 없이 골라 주세요"
        case "pace":
            return None if isinstance(value, str) and value in PACES else "여행 속도는 느긋하게·보통·알차게 중 하나예요"
        case "place_budget":
            return None if isinstance(value, str) and value in BUDGETS else "장소 예산은 1만 원 이하·3만 원 이하·더 써도 됨·상관없음 중 하나예요"
    return f"알 수 없는 옵션: {name}"


def get_option(state: TripState, name: str) -> Any:
    """state에 없으면 기본값(TRAVELER_DEFAULTS)."""
    return state.traveler.get(name, TRAVELER_DEFAULTS.get(name))


def set_user_option(state: TripState, name: str, value: Any) -> tuple[TripState, str | None]:
    """(새 상태, 오류). 값 검사 → 사본에 적용 → 변경 이력 1건. 잘못된 값이면 원래 상태와 이유를 돌려준다."""
    if error := _check_option(state, name, value):
        return state, error
    before = get_option(state, name)
    if before == value:
        return state, None
    new = state.model_copy(deep=True)
    new.traveler[name] = deepcopy(value)
    new.options_log = [*getattr(state, "options_log", []), {"name": name, "before": before, "after": value}]
    return new, None


def recheck_after_options(state: TripState) -> list[dict[str, Any]]:
    """옵션을 바꾼 뒤 승인 대기 제안이 아직 조건을 통과하는지. 제안은 바꾸지 않는다(사용자 확인 후 반영).

    [{proposal_id, valid, reason, recommended}] — recommended는 지금 옵션의 추천 대안(없으면 None).
    """
    from reroute.tools import (  # alternatives가 이 모듈을 import하므로 순환을 피해 안에서
        alternatives,
        calc,
    )

    rows = []
    for p in state.proposals:
        if p.status != "pending_approval":
            continue
        base = source_record(p, state)
        if base is None or not base.get("key"):
            rows.append({"proposal_id": p.proposal_id, "valid": False, "reason": "제안 근거를 찾지 못해 다시 계산 못 함",
                         "recommended": None})
            continue
        if base.get("flight_offer"):
            probe = Event.model_validate(base["flight_offer"]["event"])
        else:
            key = base["key"]
            probe = Event(event_id=base["event_id"], source="email", source_record_id=base["source_record_id"],
                          trip_id=state.trip_id, type="flight_arrival_changed", flight=key["flight"],
                          before=key["before"], after=key["after"], occurred_at=base["occurred_at"])
        options = alternatives.find_alternatives(state, calc.propagate_delay(state, probe), {}, event=probe)
        mine = next((a for a in options if a.id == p.alternative_id), None)
        best = next((a.id for a in options if a.passed), None)
        rows.append({"proposal_id": p.proposal_id, "valid": bool(mine and mine.passed),
                     "reason": mine.reason if mine else "제안한 대안이 목록에 없음", "recommended": best})
    return rows
