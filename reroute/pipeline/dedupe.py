"""중복 차단·리비전 비교 (#17): 이미 처리한 소식은 에이전트에 넘기지 않는다."""

import hashlib
import json
from datetime import UTC, datetime

from reroute.gates import resolver
from reroute.pipeline.normalize import ChangeKey, Normalized
from reroute.tools.flight_match import matching_flights
from reroute.types import TripState

RECHECK = "같은 시각에 받은 소식이 서로 크게 달라요"  # prefilter가 이 이유는 보류(hold)로 돌린다


def dedupe(n: Normalized, state: TripState) -> str | None:
    """중복이면 이유를, 새 소식이면 None을 돌려주고 state.notified에 기록한다.
    같은 편·운항일 소식이 같은 시각(occurred_at)에 왔으면 들어온 순서로 정하지 않고 Conflict Resolver(#209)가 정한다."""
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
        if prev and e.occurred_at == datetime.fromisoformat(prev[-1]["occurred_at"]):
            ruling = _tie(prev[-1], n)
            if ruling is not None and ruling.outcome == "recheck":
                return f"{RECHECK} · {ruling.reason}, 최신 상태 유지"
            if ruling is not None and ruling.chosen is not None and ruling.chosen.event_id != e.event_id:
                return f"같은 시각 소식 · {ruling.reason}, 최신 상태 유지"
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
        "verified": bool(getattr(e, "sender_verified", False)),
    })
    return None


def _tie(prev: dict, n: Normalized) -> resolver.Ruling | None:
    """같은 시각에 온 직전 소식과 새 소식 중 무엇을 채택할지(권한 → 확정 수준 → 늦은 시각). 값이 같으면 None."""
    old, new = ChangeKey.model_validate(prev["key"]), n.key
    if old.after == new.after:
        return None
    subject = ("flight", f"{new.flight}@{new.flight_date}", "arrival")
    at = n.event.occurred_at
    claims = [resolver.Claim(subject, old.after, prev["source"], at, prev["event_id"], verified=prev.get("verified", False)),
              resolver.Claim(subject, new.after, n.event.source, at, n.event.event_id,
                             verified=bool(getattr(n.event, "sender_verified", False)))]
    return resolver.resolve(claims)


def _group(k: ChangeKey) -> tuple:
    return k.trip_id, k.flight, k.flight_date


def _digest(n: Normalized) -> str:
    body = n.event.model_dump(mode="json", exclude={"event_id", "occurred_at"})
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
