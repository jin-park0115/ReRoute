"""마지막 앱 일정 변경 한 건만 확인 후 되돌린다. 업체 요청은 건드리지 않는다."""

import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from reroute.tools import schedule, weather
from reroute.tools.timeutil import parse_aware
from reroute.types import TripState

_UNAVAILABLE = "되돌릴 수 있는 최근 일정 변경이 없어요. 앱에서 바꾼 장소·시각이나 추가한 일정을 한 번만 되돌릴 수 있어요."
_STALE = "그새 일정이나 변경 기록이 달라졌어요. 다시 확인해 주세요."


def is_undo(text: str) -> bool:
    """일반 취소나 특정 업체 예약 취소와 섞이지 않게 문장 전체를 본다."""
    words = re.sub(r"\s+", "", text).lower().rstrip(".!?")
    prefix = r"(?:방금|마지막|최근|직전|아까)?(?:일정)?"
    target = r"(?:(?:변경한|바꾼|추가한|한)(?:거|일정)|변경사항|변경|추가|거)?"
    reverse = r"(?:(?:원래대로|이전으로)(?:되)?돌려|되돌리기|되돌려|원상복구|실행취소|undo)"
    cancel_add = r"추가(?:한(?:거|일정))?(?:을|를)?취소"
    return bool(re.fullmatch(
        rf"{prefix}(?:{target}(?:을|를)?{reverse}|{cancel_add})(?:해)?(?:줘|주세요|요)?", words,
    ))


def _action(state: TripState) -> dict | None:
    log = getattr(state, "schedule_log", [])
    if not log:
        return None
    last = log[-1]
    if last.get("undo") or not last.get("after") or "before" not in last:
        return None
    item = next((i for i in state.items if i.id == last.get("item_id")), None)
    if not item or item.type not in schedule.EDITABLE or item.status == "cancelled":
        return None
    if getattr(item, "at", None) != last["after"]:
        return None
    # 예전 기록에는 장소명만 있다. 이름으로 주소나 좌표를 추측하지 않는다.
    if last["before"] == last["after"] and (
        not last.get("before_place") or not last.get("before_name")
        or last.get("after_name") != getattr(item, "name", None)
    ):
        return None
    if last["before"] is None and (getattr(item, "added_by", None) != "chat" or not item.id.startswith("USR-")):
        return None
    snapshot = json.dumps([state.trip_id, log, len(getattr(state, "vendor_requests", []))], sort_keys=True)
    return {"type": "undo_schedule", "item_id": item.id, "revision": item.revision,
            "log_digest": hashlib.sha256(snapshot.encode()).hexdigest()}


def confirm(state: TripState, action: dict, now: datetime) -> schedule.Result:
    """카드에는 복원할 값을 저장하지 않고, 확인 시 검증한 기록에서 다시 읽는다."""
    if not action or action != _action(state):
        return schedule.Result(False, _STALE)
    last = state.schedule_log[-1]
    before = last["before"]
    if (count := last.get("batch") or 1) > 1:
        return _undo_batch(state, state.schedule_log[-count:], now)
    if before is None:
        result = schedule.remove_item(state, action["item_id"])
    else:
        result = schedule.edit_item(state, action["item_id"], {"at": before}, now, action["revision"])
    if not result.ok:
        return result
    entry = result.state.schedule_log[-1]
    if place := last.get("before_place"):
        target = next(i for i in result.state.items if i.id == action["item_id"])
        target.name = last["before_name"]
        target.location = place["location"]
        target.outdoor = place["outdoor"]
        target.weather_area = place["weather_area"]
        target.place_coords = place["place_coords"]
        target.coords = place["coords"] or target.place_coords
        for key, value in (place.get("picked") or {}).items():
            setattr(target, key, value)
        if "duration_min" in place:  # 예전 기록에는 없다
            target.duration_min = place["duration_min"]
            if target.duration_min is None:
                del target.duration_min
        if hasattr(target, "indoor_visit"):
            del target.indoor_visit
        reason, blocked = weather.option_check(result.state, target, parse_aware(target.at), now)
        if blocked:
            hint = ""
            if target.weather_area:
                hint = f" {target.weather_area} 날씨 알림을 켜고 최신 예보를 확인해 주세요."
            return schedule.Result(False, f"{reason}. 장소를 되돌리지 않았어요.{hint}")
        entry.update(before_name=last["after_name"], after_name=target.name)
        result.state.schedule_log[-2].pop("before_place")
        result.message = f"{last['after_name']} → {target.name} (시각 유지)"
        if reason:
            result.message += f" · {reason}"
    entry["undo"] = True
    return result


def _undo_batch(state: TripState, entries: list[dict], now: datetime) -> schedule.Result:
    """함께 옮긴 약속을 옮긴 순서의 반대로 모두 되돌린다. 하나라도 안 되면 아무것도 바꾸지 않는다."""
    out, lines = state, []
    for entry in reversed(entries):
        item = next((i for i in out.items if i.id == entry["item_id"]), None)
        if item is None or parse_aware(item.at) != parse_aware(entry["after"]):
            return schedule.Result(False, _STALE)
        r = schedule.edit_item(out, item.id, {"at": entry["before"]}, now, item.revision)
        if not r.ok:
            return r
        out = r.state
        out.schedule_log[-1].update(undo=True, batch=len(entries))
        lines.append(r.message)
    return schedule.Result(True, "\n".join(lines), out)


def preview(state: TripState, now: datetime, text: str = "") -> dict:
    action = _action(state)
    if not action:
        return {"reply": _UNAVAILABLE}
    addition = state.schedule_log[-1]["before"] is None
    if ("추가" in text and not addition) or (addition and ("바꾼" in text or "변경한" in text)):
        return {"reply": "말씀하신 작업과 마지막 일정 변경이 달라요. 최근 일정 변경 내역을 확인해 주세요."}
    trial = confirm(state, action, now)
    if not trial.ok:
        return {"reply": trial.message}
    if addition:
        item = next(i for i in state.items if i.id == action["item_id"])
        at = parse_aware(item.at).astimezone(ZoneInfo(state.tz))
        text = f"마지막으로 추가한 {item.name}({at:%m/%d %H:%M}) 일정을 앱에서 지울까요?"
    else:
        text = f"마지막 일정 변경을 되돌릴까요? {trial.message}"
    return {"card": {"text": text, "action": action, "buttons": ["되돌리기", "취소"]}}
