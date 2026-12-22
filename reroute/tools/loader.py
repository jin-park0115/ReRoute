"""개발·평가 데이터에서 실행에 필요한 여행 상태와 이벤트만 읽는다."""

import json
from copy import deepcopy
from pathlib import Path

from reroute.tools.indoor import place_coords
from reroute.tools.timeutil import parse_aware
from reroute.tools.weather import Forecast
from reroute.types import TRAVELER_DEFAULTS, Event, TripState

ROOT = Path(__file__).resolve().parents[2]
LISTS = ("add_items", "add_legs", "plan", "legs", "alternatives")  # 점(.) 경로가 아니라 목록으로 주는 상태
ADDED = {  # 추가할 수 있는 예약과 시간 계산에 필요한 항목
    "flight": {"id", "flight", "arrive", "location", "baggage_min_checked", "baggage_min_none"},
    "rental": {"id", "name", "pickup_at", "opens", "closes", "duration_min"},
    "appointment": {"id", "name", "at", "duration_min", "location"},
}
DATA = ROOT / "sample-data"
EVAL = ROOT / "eval" / "scenarios_eval.json"
# 기존 파일(S1~S7, E01~E17)은 그대로 두고, 새 시나리오는 트랙 폴더의 자기 파일에만 넣는다(#105)
BASE = {"dev": DATA / "events.json", "eval": EVAL}
TRACKS = {"dev": DATA / "scenarios", "eval": ROOT / "eval" / "scenarios"}
WEATHER_SAMPLES = {
    "jeju", "heavy-rain", "wind", "mock-typhoon", "below", "below-repeat", "combined", "storm",
    "eval-seongsan-rain", "eval-hallim-gust", "eval-pyoseon-marginal",
    "eval-gujwa-downpour", "eval-daejeong-downpour", "eval-jocheon-wind",
    "eval-jocheon-wind-update", "eval-andeok-rain", "eval-andeok-clearing",
}


def scenario_files(kind: str) -> list[Path]:
    """기존 파일 + 트랙 폴더의 *.json(이름순)."""
    return [BASE[kind], *sorted(TRACKS[kind].glob("*.json"))]


def load_all_scenarios(kind: str) -> list[dict]:
    """kind("dev"|"eval")의 시나리오 전부. 시나리오 파일은 이 함수로만 읽는다. 같은 ID가 두 번이면 에러."""
    rows, seen = [], {}
    for path in scenario_files(kind):
        for row in json.loads(path.read_text(encoding="utf-8"))["scenarios"]:
            sid = row["scenario_id"]
            if sid in seen:
                raise ValueError(f"scenario_id 중복: {sid} ({seen[sid]}, {path.name})")
            seen[sid] = path.name
            for event in row.get("events", []):
                if event.get("source") == "weather" and event.get("forecast_id") in WEATHER_SAMPLES:
                    # 고정 예제만 읽는다. 채점기와 실행기가 같은 시간별 원문을 본다.
                    data = json.loads((DATA / "weather" / (event["forecast_id"] + ".json")).read_text(encoding="utf-8"))
                    event.update(forecast=data, body=Forecast.parse(data).text(event["tz"]))
            rows.append(row)
    return rows


def _inputs(scenario_id: str) -> tuple[dict, list]:
    for row in load_all_scenarios("eval" if scenario_id.startswith("E") else "dev"):
        if row["scenario_id"] == scenario_id:
            return row.get("state_overrides", {}), row["events"]
    raise ValueError(f"알 수 없는 시나리오: {scenario_id}")


def _check_input(value):
    # Event와 TripState는 추가 필드를 허용하므로 중첩된 정답도 차단한다.
    if isinstance(value, dict):
        if "expected" in value:
            raise ValueError("실행 입력에 expected를 넣을 수 없습니다")
        for child in value.values():
            _check_input(child)
    elif isinstance(value, list):
        for child in value:
            _check_input(child)


def apply_overrides(state_dict: dict, overrides: dict) -> dict:
    """비교 모델과 같은 입력을 쓴다. 예약과 이동 구간은 기존 항목을 덮어쓰지 않고 추가한다."""
    _check_input(overrides)
    raw = deepcopy(state_dict)
    for key in LISTS:
        if key in overrides and not isinstance(overrides[key], list):
            raise ValueError(f"{key} 목록 필요")
    # 실제 장소 시나리오(S34)는 예제 구간·이동편과 섞이지 않게 목록째 바꾼다
    for key in ("legs", "alternatives"):
        if key in overrides:
            raw[key] = deepcopy(overrides[key])
    for alt in overrides.get("alternatives", []):
        if not isinstance(alt, dict) or not all(isinstance(alt.get(k), str) and alt[k] for k in ("id", "name")):
            raise ValueError("이동편 ID와 이름 필요")
        if any(type(alt.get(k)) is not int or alt[k] < 0 for k in ("cost", "transfers", "travel_min")):
            raise ValueError("이동편 요금·환승·소요 시간은 0 이상 정수")
    for item in overrides.get("add_items", []):
        if not isinstance(item, dict) or item.get("type") not in ADDED:
            raise ValueError("추가 항목은 항공편, 렌터카, 약속만 지원합니다")
        required = ADDED[item["type"]]
        if not required.issubset(item):
            raise ValueError("추가 예약의 시간 계산에 필요한 항목 누락")
        for field in ("arrive", "depart", "pickup_at", "at"):
            if field in item:
                parse_aware(item[field])
    raw["items"].extend(deepcopy(overrides.get("add_items", [])))
    raw["legs"].extend(deepcopy(overrides.get("add_legs", [])))
    if "plan" in overrides:
        raw["plan"] = list(overrides["plan"])
    items = {item["id"]: item for item in raw["items"]}
    if len(items) != len(raw["items"]):
        raise ValueError("중복 예약 항목 ID")
    if any(item_id not in items for item_id in raw["plan"]):
        raise ValueError("일정에 없는 예약 항목")
    seen = set()
    for leg in raw["legs"]:
        if not isinstance(leg, dict):
            raise TypeError("이동 구간 객체 필요")
        pair = (leg.get("from"), leg.get("to"))
        if pair in seen or pair[0] not in items or pair[1] not in items or pair[0] == pair[1]:
            raise ValueError("중복되거나 잘못된 이동 구간")
        seen.add(pair)
        minutes = leg.get("travel_min")
        if minutes is not None and (type(minutes) is not int or minutes < 0):
            raise ValueError("잘못된 이동 시간")
    alts = {alt["id"]: alt for alt in raw.get("alternatives", [])}
    if len(alts) != len(raw.get("alternatives", [])):
        raise ValueError("중복 이동편 ID")
    for path, value in overrides.items():
        if path in LISTS:
            continue
        match path.split("."):
            # 새 옵션(TRAVELER_DEFAULTS)은 시나리오가 적은 경우에만 상태에 넣는다(안 적으면 기존 입력 그대로 → 녹화 호환)
            case ["traveler", field] if (field in raw["traveler"] or field in TRAVELER_DEFAULTS
                                         or field in ("passengers", "seat_preference")):
                raw["traveler"][field] = value
            case ["items", item_id, "reservation_id"] if item_id in items and items[item_id]["type"] == "rental":
                items[item_id]["reservation_id"] = value
            case ["items", item_id, "depart"] if item_id in items and items[item_id]["type"] == "flight":
                items[item_id]["depart"] = parse_aware(value).isoformat()
            # 숙소 주소는 숙소까지 이동시간 조회용(예약 메일의 주소와 같은 값), 렌터카 주소는 지도 표시용
            case ["items", item_id, "location"] if item_id in items and items[item_id]["type"] in ("ticket", "hotel", "rental"):
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("장소가 필요합니다")
                items[item_id]["location"] = value
            case ["items", item_id, "outdoor"] if item_id in items:
                if type(value) is not bool:
                    raise ValueError("야외 여부는 true 또는 false만 허용합니다")
                items[item_id]["outdoor"] = value
            case ["items", item_id, "place_coords"] if item_id in items:  # 지도에 표시할 실제 위치(S34)
                items[item_id]["place_coords"] = value
            case ["items", item_id, field] if item_id in items and field not in ("id", "type"):
                if field not in items[item_id] and field != "open_24h":
                    raise ValueError(f"알 수 없는 항목 필드: {path}")
                items[item_id][field] = value
            # 대안의 이동 수단(mode, #109)은 시나리오가 적을 때만: trip_state에 넣으면 녹화 응답이 모두 바뀐다
            case ["alternatives", alt_id, "mode"] if alt_id in alts:
                alts[alt_id]["mode"] = value
            case _:
                raise ValueError(f"잘못된 상태 경로: {path}")
    if any("place_coords" in item and not place_coords(item["place_coords"]) for item in raw["items"]):
        raise ValueError("지도 위치는 위도와 경도 숫자")
    _check_input(raw)
    return raw


def _state(overrides: dict) -> TripState:
    raw = json.loads((DATA / "trip_state.json").read_text(encoding="utf-8"))
    return TripState.model_validate(apply_overrides(raw, overrides))


def _events(rows: list) -> list[Event]:
    _check_input(rows)
    events = [Event.model_validate(row) for row in rows]
    for event in events:
        for stamp in (event.occurred_at, event.before, event.after):
            if stamp is not None:
                parse_aware(stamp)
    return events


def load_trip_state(scenario_id: str | None = None) -> TripState:
    return _state({} if scenario_id is None else _inputs(scenario_id)[0])


def load_scenario(scenario_id: str) -> list[Event]:
    return _events(_inputs(scenario_id)[1])


def load_scenario_inputs(scenario_id: str) -> tuple[TripState, list[Event]]:
    overrides, rows = _inputs(scenario_id)
    return _state(overrides), _events(rows)
