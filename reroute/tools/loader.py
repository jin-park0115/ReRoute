"""임시 구현(#3). 실제 구현: #4 상재 — state_overrides 적용, expected 제거."""

import json
from pathlib import Path

from reroute.types import Event, TripState

DATA = Path(__file__).resolve().parents[2] / "sample-data"


def load_trip_state() -> TripState:
    return TripState.model_validate_json((DATA / "trip_state.json").read_text(encoding="utf-8"))


def load_scenario(scenario_id: str) -> list[Event]:
    scenarios = json.loads((DATA / "events.json").read_text(encoding="utf-8"))["scenarios"]
    scenario = next(s for s in scenarios if s["scenario_id"] == scenario_id)
    return [Event.model_validate(e) for e in scenario["events"]]
