"""임시 구현(#3): S1 고정값. 실제 구현: #13 상재."""

from datetime import datetime
from typing import Any

from reroute.types import Alternative, Impact, TripState


def find_alternatives(state: TripState, impact: Impact, policy: dict[str, Any]) -> list[Alternative]:
    return [
        Alternative(id="ALT-TAXI", cost=42000, transfers=0,
                    arrive=datetime.fromisoformat("2027-05-24T21:40:00+09:00"),
                    passed=True, reason="추가 비용 5만 원 이내, 환승 없음, 가장 빠른 축"),
        Alternative(id="ALT-CALLTAXI", cost=58000, transfers=0,
                    arrive=datetime.fromisoformat("2027-05-24T21:35:00+09:00"),
                    passed=False, reason="추가 비용 5만 원 초과"),
    ]
