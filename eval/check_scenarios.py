"""개발·평가 시나리오의 형식과 시간 계산 정답을 오프라인으로 검사한다."""

import json
import re
from collections import Counter
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import get_args

from pydantic import ValidationError

from reroute.tools.loader import LISTS, apply_overrides, load_trip_state, scenario_files
from reroute.types import DecisionKind, Event, ProposalStatus

ROOT = Path(__file__).resolve().parents[1]
FILES = {"dev": ROOT / "sample-data/events.json", "eval": ROOT / "eval/scenarios_eval.json"}  # 기존 고정 세트
CATEGORIES = ("intervene", "hold", "silent", "resume")
REQUIRED = {"category", "alert_expected", "decision_per_event", "at_risk",
            "proposal_status_final", "citations_required"}
ANSWER_KEYS = REQUIRED | {"expected", "decision", "timing", "vendor_status_final",
                          "proposal_status", "citations", "recommended", "outputs",
                          "not_expected", "notes", "hotel_arrival", "buffer_warning",
                          "extracted", "calc", "final_status", "question", "reply_deadline",
                          "schedule_change"}


def calculate_timing(arrival, overrides):
    """마지막 도착 시각과 초기 수하물·지점 조건으로 timing 전체를 재계산한다."""
    start = datetime.fromisoformat(arrival)
    if start.utcoffset() is None:
        raise ValueError("arrival에 시간대 필요")
    closes = overrides.get("items.CAR-1.closes", "20:00")
    shuttle = next((leg["travel_min"] for leg in overrides.get("legs", [])
                    if (leg["from"], leg["to"]) == ("FLT-1", "CAR-1")), 15)
    taxi = next((alt["travel_min"] for alt in overrides.get("alternatives", []) if alt["id"] == "ALT-TAXI"), 50)

    def for_bag(bag):
        exit_at = start + timedelta(minutes=20 if bag else 10)
        counter = exit_at + timedelta(minutes=shuttle)
        done = counter + timedelta(minutes=20)
        hotel = exit_at + timedelta(minutes=taxi)
        result = {
            "checked_bag": bag,
            "airport_exit": exit_at.isoformat(),
            "rental_counter": counter.isoformat(),
            "pickup_done": done.isoformat(),
            "dinner_late": exit_at > start.replace(hour=20, minute=45, second=0, microsecond=0),
            "taxi_hotel_arrival": hotel.isoformat(),
            "hotel_ok": hotel <= start.replace(hour=23, minute=0, second=0, microsecond=0),
        }
        if closes is not None:
            deadline = datetime.combine(start.date(), time.fromisoformat(closes), start.tzinfo)
            result["pickup_ok"] = overrides.get("items.CAR-1.open_24h") is True or done <= deadline
        return result

    bag = overrides.get("traveler.checked_bag", True)
    if bag is None:
        return {"arrival": arrival, "if_bag": for_bag(True), "if_no_bag": for_bag(False)}
    if type(bag) is not bool:
        raise ValueError("traveler.checked_bag은 true, false 또는 null이어야 함")
    return dict(arrival=arrival, **for_bag(bag))


# TODO: #12 propagate_delay 구현 후 이 독립 계산 정답과 대조한다.
def answer_keys(value):
    if isinstance(value, dict):
        yield from ANSWER_KEYS.intersection(value)
        for child in value.values():
            yield from answer_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from answer_keys(child)


def check_scenario(scenario):
    errors = []
    expected = scenario.get("expected")
    if not isinstance(expected, dict):
        errors.append("expected 객체 필요")
        expected = {}
    missing = REQUIRED - expected.keys()
    if missing:
        errors.append(f"expected 필수 키 누락 {sorted(missing)}")
    if expected.get("category") not in CATEGORIES:
        errors.append("category 오류")
    if type(expected.get("alert_expected")) is not bool:
        errors.append("alert_expected 불리언 필요")
    if expected.get("proposal_status_final") not in (None, *get_args(ProposalStatus)):
        errors.append("proposal_status_final 오류")
    if "vendor_status_final" in expected and expected["vendor_status_final"] not in (
        "not_requested", "waiting", "confirmed", "declined", "timeout"
    ):
        errors.append("vendor_status_final 오류")

    overrides = scenario.get("state_overrides")
    if not isinstance(overrides, dict):
        errors.append("state_overrides 객체 필요")
        overrides = {}
    extra = set(LISTS)
    if extra.intersection(overrides):
        try:
            apply_overrides(load_trip_state().model_dump(mode="json"), overrides)
        except (ValueError, KeyError, TypeError) as exc:
            errors.append(f"추가 일정 오류 {exc}")
    for key in overrides:
        if key in extra:
            continue
        if not re.fullmatch(r"(traveler|items\.[^.]+)\.[^.]+|alternatives\.[^.]+\.mode", key):  # mode: #109
            errors.append(f"state_overrides 경로 오류 {key}")

    event_ids, record_ids = set(), set()
    previous = arrival = None
    events = scenario.get("events")
    if not isinstance(events, list) or not events:
        errors.append("events에는 하나 이상의 이벤트 필요")
        events = []
    for index, raw in enumerate(events, 1):
        if keys := sorted(set(answer_keys(raw))):
            errors.append(f"events[{index}] 정답 키 포함 {keys}")
        try:
            event = Event.model_validate(raw)
        except ValidationError as exc:
            errors.append(f"events[{index}] {exc}")
            continue
        label = event.event_id
        if not label or label in event_ids:
            errors.append(f"event_id 공란 또는 중복 {label}")
        if not event.source_record_id or event.source_record_id in record_ids:
            errors.append(f"{label} source_record_id 공란 또는 중복")
        event_ids.add(label)
        record_ids.add(event.source_record_id)
        if event.trip_id != "TRIP-JEJU-01" or raw.get("tz") != "Asia/Seoul":
            errors.append(f"{label} trip_id 또는 tz 오류")
        if event.occurred_at.utcoffset() != timedelta(hours=9):
            errors.append(f"{label} occurred_at에 +09:00 필요")
        else:
            if previous and previous > event.occurred_at:
                errors.append(f"{label} occurred_at 순서 오류")
            previous = event.occurred_at
        if event.after is not None:
            arrival = event.after.isoformat()

    decisions = expected.get("decision_per_event")
    if not isinstance(decisions, dict):
        errors.append("decision_per_event 객체 필요")
        decisions = {}
    if decisions.keys() != event_ids:
        errors.append("decision_per_event 키와 event_id 집합 불일치")
    for label, decision in decisions.items():
        if decision not in get_args(DecisionKind):
            errors.append(f"{label} DecisionKind 오류 {decision!r}")
    for field in ("at_risk", "citations_required", "not_expected"):
        values = expected.get(field, [])
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            errors.append(f"{field} 문자열 목록 필요")
        elif field == "citations_required" and not record_ids.issuperset(values):
            errors.append("citations_required에 없는 source_record_id 참조")
    if "timing" in expected:
        try:
            calculated = calculate_timing(arrival, overrides)
            # JSON 비교는 true와 1도 구분한다.
            if json.dumps(calculated, sort_keys=True) != json.dumps(expected["timing"], sort_keys=True):
                errors.append(f"timing 불일치 (재계산 {calculated})")
        except (ValueError, TypeError, OverflowError) as exc:
            errors.append(f"timing 계산 불가 {exc}")
    return errors


def check_scenarios(files=None):
    errors, seen = [], set()
    counts = {name: Counter() for name in FILES}
    alerts_false = Counter()
    for name, path in (FILES if files is None else files).items():
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{path} {exc}")
            continue
        if not isinstance(doc, dict) or not isinstance(doc.get("scenarios"), list):
            errors.append(f"{name} scenarios 목록 필요")
            continue
        if doc.get("set") != name:
            errors.append(f"{name} set 불일치")
        rows = doc["scenarios"]
        required_count = 7 if name == "dev" else 17
        if len(rows) != required_count:
            errors.append(f"{name} {len(rows)}건 (기대 {required_count})")
        ids = {f"S{i}" if name == "dev" else f"E{i:02}" for i in range(1, required_count + 1)}
        for i, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                errors.append(f"{name}[{i}] 객체 필요")
                continue
            sid = row.get("scenario_id")
            if not isinstance(sid, str) or sid not in ids:
                errors.append(f"{name}[{i}] scenario_id 오류 {sid!r}")
            if isinstance(sid, str):
                if sid in seen:
                    errors.append(f"scenario_id 중복 {sid}")
                seen.add(sid)
            errors.extend(f"{name}/{sid} {msg}" for msg in check_scenario(row))
            expected = row.get("expected")
            if isinstance(expected, dict):
                category = expected.get("category")
                if category in CATEGORIES:
                    counts[name][category] += 1
                if expected.get("alert_expected") is False:
                    alerts_false[name] += 1
    if files is None:  # 트랙 파일(#105): 건수·번호 고정 검사 없이 형식과 중복만
        for name in FILES:
            for path in scenario_files(name)[1:]:
                for row in json.loads(path.read_text(encoding="utf-8"))["scenarios"]:
                    sid = row.get("scenario_id")
                    # _inputs는 앞글자(S/E)로 dev·eval을 고르므로 다른 앞글자는 실행할 수 없다
                    if not isinstance(sid, str) or not sid.startswith("S" if name == "dev" else "E"):
                        errors.append(f"{path.name} {name} 트랙에 맞지 않는 scenario_id {sid!r}")
                    if sid in seen:
                        errors.append(f"scenario_id 중복 {sid}")
                    seen.add(sid)
                    errors.extend(f"{path.name}/{sid} {msg}" for msg in check_scenario(row))
    for category in CATEGORIES:
        total = sum(c[category] for c in counts.values())
        if total != 6:
            errors.append(f"{category} {total}건 (기대 6)")
    return errors, counts, alerts_false


def main():
    errors, counts, alerts_false = check_scenarios()
    if errors:
        print(*errors, sep="\n")
        return 1
    dev, evaluation = counts["dev"], counts["eval"]
    print(f"{'category':<22} {'dev':>3} {'eval':>4} {'total':>5}")
    for label, d, e in [
        *((c, dev[c], evaluation[c]) for c in CATEGORIES),
        ("total", dev.total(), evaluation.total()),
        ("alert_expected=false", alerts_false["dev"], alerts_false["eval"]),
    ]:
        print(f"{label:<22} {d:>3} {e:>4} {d+e:>5}")
    tracks = track_counts()
    if tracks:  # 위 표는 기존 고정 세트(분류별 6건 규칙) 기준. 트랙 파일(#105)은 따로 센다
        print(f"\n{'track':<22} {'dev':>3} {'eval':>4} {'total':>5}")
        for track, c in tracks.items():
            print(f"{track:<22} {c['dev']:>3} {c['eval']:>4} {c['dev'] + c['eval']:>5}")
        td = dev.total() + sum(c["dev"] for c in tracks.values())
        te = evaluation.total() + sum(c["eval"] for c in tracks.values())
        print(f"{'all (고정+트랙)':<22} {td:>3} {te:>4} {td + te:>5}")
    return 0


def track_counts() -> dict[str, Counter]:
    """트랙 파일별 시나리오 수 {트랙 이름: {dev, eval}}. 비어 있는 트랙은 뺀다."""
    tracks: dict[str, Counter] = {}
    for name in FILES:
        for path in scenario_files(name)[1:]:
            rows = json.loads(path.read_text(encoding="utf-8"))["scenarios"]
            if rows:
                tracks.setdefault(path.stem, Counter())[name] += len(rows)
    return dict(sorted(tracks.items()))


if __name__ == "__main__":
    raise SystemExit(main())
