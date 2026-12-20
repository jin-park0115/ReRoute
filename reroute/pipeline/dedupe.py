"""중복 차단·리비전 비교 (#17): 이미 처리한 소식은 에이전트에 넘기지 않는다."""

import hashlib
import json
from datetime import UTC, datetime

from reroute.pipeline.normalize import ChangeKey, Normalized
from reroute.tools.flight_match import matching_flights
from reroute.types import TripState


def dedupe(n: Normalized, state: TripState) -> str | None:
    """중복이면 이유를, 새 소식이면 None을 돌려주고 state.notified에 기록한다."""
    e = n.event
    digest = _digest(n)

    same = [r for r in state.notified if (r["source"], r["source_record_id"]) == (e.source, e.source_record_id)]
    if same:
        if same[-1]["hash"] == digest:
            return "같은 원본 재수집"
        if e.occurred_at <= datetime.fromisoformat(same[-1]["occurred_at"]):
            return "같은 원본의 과거 버전"

    revision = None
    if n.key:
        k = n.key
        prev = [r for r in state.notified if r.get("key") and _group(ChangeKey.model_validate(r["key"])) == _group(k)]
        if prev and e.occurred_at < datetime.fromisoformat(prev[-1]["occurred_at"]):
            return "정정 이후 늦게 온 과거 소식, 최신 상태 유지"
        (flight,) = matching_flights(state, e)  # normalize가 한 건으로 확인한 예약
        current = (ChangeKey.model_validate(prev[-1]["key"]).after if prev
                   else datetime.fromisoformat(flight.arrive).astimezone(UTC))
        if not prev and e.source == "kac":
            # 복원한 택시 견적에는 직전 도착 시각만 남아 정시 복귀가 첫 정정일 수 있다.
            current = k.before
        if k.after == current:
            return f"{prev[-1]['event_id']}로 이미 받은 같은 변경" if prev else "예약에 이미 반영된 시각"
        revision = flight.revision + len(prev) + 1

    state.notified.append({
        "event_id": e.event_id, "source": e.source, "source_record_id": e.source_record_id,
        "hash": digest, "occurred_at": e.occurred_at.isoformat(),
        "key": n.key.model_dump(mode="json") if n.key else None, "revision": revision,
    })
    return None


def _group(k: ChangeKey) -> tuple:
    return k.trip_id, k.flight, k.flight_date


def _digest(n: Normalized) -> str:
    body = n.event.model_dump(mode="json", exclude={"event_id", "occurred_at"})
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
