"""앱 일정 변경 한 건만 되돌리는 확인 카드."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.agent import chat_undo
from reroute.tools import schedule
from reroute.tools.loader import load_scenario_inputs

NOW = datetime.fromisoformat("2027-05-24T15:00:00+09:00")


@pytest.fixture
def trip():
    return load_scenario_inputs("S1")[0]


@pytest.fixture
def edited(trip):
    return schedule.edit_item(trip, "APT-1", {"shift_min": 30}, NOW).state


def _add(state):
    return schedule.add_item(state, {"name": "카페", "at": "2027-05-25T10:00:00+09:00"}, NOW).state


@pytest.mark.parametrize("text", ["방금 바꾼 거 되돌려 줘", "마지막 일정 변경 되돌리기", "원래대로 돌려줘", "undo"])
def test_undo_words(text):
    assert chat_undo.is_undo(text)


@pytest.mark.parametrize("text", ["취소", "렌터카 예약 되돌려줘", "업체 요청 취소", "되돌리지 마"])
def test_unrelated_words(text):
    assert not chat_undo.is_undo(text)


def test_reverse_time_once(edited):
    original = edited.model_dump()
    card = chat_undo.preview(edited, NOW)["card"]
    assert "21:15 → 20:45" in card["text"] and card["buttons"] == ["되돌리기", "취소"]
    result = chat_undo.confirm(edited, card["action"], NOW)
    assert result.ok and edited.model_dump() == original
    item = next(i for i in result.state.items if i.id == "APT-1")
    assert item.at == edited.schedule_log[-1]["before"] and item.revision == 3
    assert result.state.schedule_log[-1]["undo"]
    assert "card" not in chat_undo.preview(result.state, NOW)
    assert not chat_undo.confirm(result.state, card["action"], NOW).ok


def test_reverse_latest_addition(edited):
    state = _add(edited)
    card = chat_undo.preview(state, NOW)["card"]
    assert "카페" in card["text"] and "05/25 10:00" in card["text"]
    result = chat_undo.confirm(state, card["action"], NOW)
    assert result.ok and result.state.items[-1].status == "cancelled"
    assert result.state.items[:-1] == edited.items
    assert "card" not in chat_undo.preview(result.state, NOW)


@pytest.mark.parametrize("change", ["revision", "log", "addition", "protected", "time", "request"])
def test_stale_card(edited, change):
    action = chat_undo.preview(edited, NOW)["card"]["action"]
    item = next(i for i in edited.items if i.id == "APT-1")
    if change == "revision":
        item.revision += 1
    elif change == "log":
        edited.schedule_log[-1]["before"] = "2027-05-24T19:00:00+09:00"
    elif change == "addition":
        edited = _add(edited)
    elif change == "protected":
        edited.traveler["must_keep"] = [item.id]
    elif change == "time":
        item.at = "2027-05-24T22:00:00+09:00"
    else:
        edited.vendor_requests = [{"item_id": "CAR-1"}]
    assert not chat_undo.confirm(edited, action, NOW).ok


def test_recheck_time_at_confirmation(edited):
    action = chat_undo.preview(edited, NOW)["card"]["action"]
    result = chat_undo.confirm(edited, action, NOW.replace(hour=21))
    assert not result.ok and "이미 지난" in result.message


def test_no_vendor_or_synthetic_addition(trip):
    trip.vendor_requests = [{"item_id": "CAR-1"}]
    assert "card" not in chat_undo.preview(trip, NOW)
    for item in trip.items:
        trip.schedule_log = [{"item_id": item.id, "before": None, "after": getattr(item, "at", "vendor")}]
        assert "card" not in chat_undo.preview(trip, NOW)


def test_protected_addition(trip):
    state = _add(trip)
    state.traveler["must_keep"] = [state.items[-1].id]
    assert "꼭 지킬" in chat_undo.preview(state, NOW)["reply"]


def test_explicit_undo_kind(edited):
    edit = "방금 바꾼 일정 원래대로 돌려줘"
    add = "방금 추가한 일정 취소해줘"
    assert chat_undo.is_undo(edit) and chat_undo.is_undo(add)
    assert "card" in chat_undo.preview(edited, NOW, edit)
    assert "card" not in chat_undo.preview(edited, NOW, add)
    added = _add(edited)
    assert "card" in chat_undo.preview(added, NOW, add)
    assert "card" not in chat_undo.preview(added, NOW, edit)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})
    c = TestClient(api.app)
    assert c.post("/reset").is_success
    return c


def _ask(client, text):
    response = client.post("/chat", json={"text": text})
    assert response.is_success
    return response.json()


def _confirm(client, out, ok=True):
    return client.post("/chat/confirm", json={"card_id": out["card"]["card_id"], "ok": ok})


@pytest.mark.parametrize("text,undo", [
    ("약속 30분 늦춰줘", "방금 바꾼 일정 원래대로 돌려줘"),
    ("내일 오전 10시 카페 추가해줘", "방금 추가한 일정 취소해줘"),
])
def test_chat_undo_cancel_and_confirm(client, text, undo):
    first = _ask(client, text)
    assert not first["trip"]["schedule_log"]
    changed = _confirm(client, first).json()["trip"]["schedule_log"]
    assert len(changed) == 1
    preview = _ask(client, undo)
    assert preview["llm_calls"] == 0 and preview["trip"]["schedule_log"] == changed
    assert preview["card"]["buttons"] == ["되돌리기", "취소"]
    assert _confirm(client, preview, False).json()["trip"]["schedule_log"] == changed
    again = _ask(client, undo)
    response = _confirm(client, again)
    assert response.is_success
    log = response.json()["trip"]["schedule_log"]
    assert len(log) == 2 and log[-1]["undo"] and log[-1]["after"] == changed[0]["before"]
    assert _ask(client, "되돌려줘")["card"] is None


def test_chat_undo_after_another_change(client):
    assert _confirm(client, _ask(client, "약속 30분 늦춰줘")).is_success
    preview = _ask(client, "되돌려줘")
    added = _confirm(client, _ask(client, "내일 오전 10시 카페 추가해줘"))
    assert added.is_success
    stale = _confirm(client, preview)
    assert stale.status_code == 409
    assert stale.json()["trip"]["schedule_log"] == added.json()["trip"]["schedule_log"]
