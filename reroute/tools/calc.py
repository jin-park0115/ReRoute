"""임시 구현(#3): S1 고정값. 실제 구현: #12 상재."""

from reroute.types import Event, Impact, TripState


def propagate_delay(state: TripState, event: Event) -> Impact:
    return Impact(
        at_risk=["CAR-1", "APT-1"],
        calc_steps=[
            "20:30 도착 + 수하물 20분 = 20:50 공항 출발",
            "20:50 + 셔틀 15분 = 21:05 카운터 > 20:00 마감 → 오늘 렌터카 픽업 불가",
            "20:50 공항 출발 > 20:45 약속 → 지각 확정",
        ],
        new_times={"FLT-1": event.after} if event.after else {},
    )
