"""들어오는 관문: 정규화(#16) → 중복 차단(#17). 사전 차단 규칙(#18)은 이 뒤에 붙인다."""

from typing import Any

from reroute.pipeline.dedupe import dedupe
from reroute.pipeline.normalize import normalize
from reroute.types import Event, TripState


def gate_in(event: Event, state: TripState) -> dict[str, Any]:
    n = normalize(event, state)
    if n.status == "hold":
        return {"pass": False, "decision": "hold", "reason": n.reason}
    if n.status == "unrelated":
        return {"pass": False, "decision": "silent_no_impact", "reason": n.reason}
    if reason := dedupe(n, state):
        return {"pass": False, "decision": "silent_duplicate", "reason": reason}
    return {"pass": True, "decision": None, "reason": "새 소식"}
