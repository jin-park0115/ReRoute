from datetime import datetime

import pytest

from reroute.agent import chat
from reroute.agent.chat_sequence import respond_next, split_request
from reroute.tools.loader import load_scenario_inputs

NOW = datetime.fromisoformat("2027-05-24T15:00:00+09:00")


@pytest.fixture
def state():
    return load_scenario_inputs("S1")[0]


def test_add_needs_own_card(state):
    before = state.model_dump()
    first, second = split_request("저녁 약속 30분 늦추고 내일 10시 카페 추가해줘", state, NOW)
    assert first.minutes == 30 and first.kind == "edit"
    assert chat.respond(first, state, NOW)["card"]["action"]["type"] == "edit_item"
    out = respond_next(chat.Intent.model_validate(second.model_dump()), state, NOW)
    assert out["action"] is None
    assert out["card"]["action"]["item"] == {"name": "카페", "at": "2027-05-25T10:00:00+09:00"}
    assert state.model_dump() == before


def test_hotel_uses_confirmed_state(state):
    first, second = split_request("약속 30분 늦추고 호텔에도 연락해야 할지 확인해줘", state, NOW)
    assert second.kind == "status"
    next(i for i in state.items if i.id == first.item_id).at = "2027-05-24T22:30:00+09:00"
    out = respond_next(second, state, NOW)
    assert "체크인 마감" in out["reply"] and "연락하세요" in out["reply"] and "미발송" in out["reply"]
    assert out["action"] is out["card"] is None


def test_status_and_single(state):
    assert split_request("약속 30분 늦춰줘", state, NOW) is None
    _, status = split_request("내일 10시 카페 추가하고 렌터카 상태 알려줘", state, NOW)
    assert status.kind == "status"
    assert respond_next(status, state, NOW)["reply"] == chat.status_text(state, status.item_id)


@pytest.mark.parametrize("tail", ["호텔에 보내줘", "승인해줘", "추가하지 마", "카페 추가해줘",
                                  "내일 28시 카페 추가해줘", "호텔도 늦추고 약속 10분 당겨줘"])
def test_ambiguous_never_falls_through(state, tail):
    assert all(i.kind == "unclear" for i in split_request("약속 30분 늦추고 " + tail, state, NOW))
    assert respond_next(chat.Intent(kind="approve"), state, NOW)["card"] is None


def test_explicit_connector_and_multiple_times(state):
    first, second = split_request("약속 30분 늦춰줘. 그리고 내일 10시 카페 추가해줘", state, NOW)
    assert first.minutes == 30 and second.title == "카페"
    first, _ = split_request("약속 30분 늦추고 내일 10시 또는 11시 카페 추가해줘", state, NOW)
    assert first.kind == "unclear"


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from reroute import api

    c = TestClient(api.app)
    assert c.post("/reset").is_success
    return c


def test_second_request_keeps_its_own_words(client):
    """'저녁'은 둘째 요청의 말이라 7시는 19:00이고, 첫 요청의 '오후'를 빌리지 않는다."""
    first = client.post("/chat", json={"text": "내일 오후 3시 카페 추가하고 내일 7시 저녁 추가해줘"}).json()["card"]
    assert first["action"]["item"]["at"] == "2027-05-25T15:00:00+09:00"
    then = client.post("/chat/confirm", json={"card_id": first["card_id"], "ok": True}).json()["trip"]["chat"][-1]["card"]
    assert then["action"]["item"]["at"] == "2027-05-25T19:00:00+09:00"


def test_both_unclear_hours_in_a_sequence_are_asked_in_turn(client):
    reply = client.post("/chat", json={"text": "내일 10시 카페 추가하고 내일 5시 산책 추가해줘"}).json()
    assert reply["card"] is None and "카페, 05/25 오전 10시인가요, 오후 10시인가요?" in reply["reply"]
    reply = client.post("/chat", json={"text": "오전"}).json()
    assert reply["card"] is None and "산책, 05/25 오전 5시인가요, 오후 5시인가요?" in reply["reply"]
    first = client.post("/chat", json={"text": "오후"}).json()["card"]
    assert first["action"]["item"]["at"] == "2027-05-25T10:00:00+09:00"
    then = client.post("/chat/confirm", json={"card_id": first["card_id"], "ok": True}).json()["trip"]["chat"][-1]["card"]
    assert then["action"]["item"]["at"] == "2027-05-25T17:00:00+09:00"


@pytest.mark.parametrize("text,asked,name", [
    ("내일 오전 10시 카페 추가하고 내일 5시 산책 추가해줘", "산책", "카페"),
    ("내일 10시 카페 추가하고 내일 오후 5시 산책 추가해줘", "카페", "카페"),
    ("약속 내일 9시로 바꾸고 내일 17시 산책 추가해줘", "약속", None),
])
def test_only_the_unclear_hour_of_a_sequence_is_asked(client, text, asked, name):
    reply = client.post("/chat", json={"text": text}).json()
    assert reply["card"] is None and asked in reply["reply"].split(",")[0] and "인가요?" in reply["reply"]
    card = client.post("/chat", json={"text": "오전"}).json()["card"]
    assert card and (name is None or card["action"]["item"]["name"] == name)


def test_unclear_hour_in_a_sequence_is_asked_first(client):
    text = "저녁 약속 30분 늦추고 내일 8시 카페 추가해줘"  # '저녁'은 앞 요청의 말이라 카페 시각을 정하지 못한다
    asked = client.post("/chat", json={"text": text}).json()
    assert asked["card"] is None and "카페, 05/25 오전 8시인가요, 오후 8시인가요?" in asked["reply"]
    first = client.post("/chat", json={"text": "오후"}).json()
    assert first["card"]["action"]["type"] == "edit_item" and first["trip"]["chat"][-2]["text"] == "오후"
    then = client.post("/chat/confirm", json={"card_id": first["card"]["card_id"], "ok": True}).json()["trip"]["chat"][-1]["card"]
    assert "20:00" in then["text"]


def _card(client, text="저녁 약속 30분 늦추고 내일 오전 10시 카페 추가해줘"):
    response = client.post("/chat", json={"text": text}).json()
    assert "_next" not in response and "_next" not in response["card"]
    return response["card"]["card_id"]


def _confirm(client, card_id, ok=True, status=200):
    response = client.post("/chat/confirm", json={"card_id": card_id, "ok": ok})
    assert response.status_code == status
    return response.json()["trip"]


@pytest.mark.parametrize("cancel_at", [None, 1, 2])
def test_sequence_confirm_each_card(client, cancel_at):
    first = _card(client)
    assert not client.get("/trip").json()["schedule_log"]
    trip = _confirm(client, first, cancel_at != 1)
    if cancel_at == 1:
        assert not trip["schedule_log"] and not trip["chat"][-1].get("card")
        return
    assert len(trip["schedule_log"]) == 1
    assert next(i for i in trip["items"] if i["id"] == "APT-1")["at"].endswith("21:15:00+09:00")
    assert not any(i.get("name") == "카페" for i in trip["items"])
    second = trip["chat"][-1]["card"]["card_id"]
    assert second != first
    trip = _confirm(client, second, cancel_at != 2)
    assert len(trip["schedule_log"]) == (1 if cancel_at else 2)
    assert any(i.get("name") == "카페" for i in trip["items"]) == (cancel_at is None)
    assert client.post("/chat/confirm", json={"card_id": second}).status_code == 404


def test_sequence_hotel_no_send(client):
    first = _card(client, "약속 30분 늦추고 호텔에도 연락해야 할지 확인해줘")
    trip = _confirm(client, first)
    assert len(trip["schedule_log"]) == 1 and not trip["vendor_requests"]
    assert not trip["chat"][-1].get("card")
    assert "미발송" in trip["chat"][-1]["text"]


def test_stale_first_stops_sequence(client):
    stale = _card(client)
    _confirm(client, _card(client, "약속 15분 늦춰줘"))
    trip = _confirm(client, stale, status=409)
    assert len(trip["schedule_log"]) == 1 and not trip["chat"][-1].get("card")
    assert not any(i.get("name") == "카페" for i in trip["items"])


def test_shift_then_check_hotel_in_spoken_korean(state):
    first, second = split_request("저녁 약속 한 시간 미루고 호텔에도 연락해야 할지 확인해줘", state, NOW)
    assert (first.kind, first.minutes, second.kind) == ("edit", 60, "status")
    assert second.query == first.item_id
