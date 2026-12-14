"""임시 구현(#3): 모두 통과. 실제 구현: #17 중복 차단·#18 사전 차단 진."""

from typing import Any

from reroute.types import Event, TripState


def gate_in(event: Event, state: TripState) -> dict[str, Any]:
    return {"pass": True, "decision": None, "reason": "임시 관문: 모두 통과"}
