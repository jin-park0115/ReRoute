"""임시 구현(#3): 변경 없음. 실제 구현: #20 진."""

from typing import Any

from reroute.types import Proposal, TripState


def recheck(proposal: Proposal, state: TripState) -> dict[str, Any]:
    return {"ok": True, "changed": False}
