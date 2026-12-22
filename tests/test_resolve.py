"""충돌 해결 후보(#170): 코드가 후보를 만들고 순위를 정한다. 모델 호출 없음, 원본 상태 불변."""

from datetime import datetime

import pytest

from reroute import api
from reroute.agent import chat
from reroute.tools import resolve

NOW = datetime.fromisoformat("2027-05-24T15:00:00+09:00")


@pytest.fixture(autouse=True)
def fresh_daily_count(monkeypatch):
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})


@pytest.fixture
def s1():
    api.reset("S1")
    return api._S["state"]


def _at(s):
    return datetime.fromisoformat(s)


def _travel(state, minutes):
    next(leg for leg in state.legs if leg["from"] == "APT-1")["travel_min"] = minutes


@pytest.mark.parametrize(("number", "name", "expected"), [
    ("KE1207", None, "KE1207"), ("KE1207", "제주행", "KE1207"), (None, "제주행", "제주행"), (None, None, "FLT-1"),
])
def test_flight_inquiry_and_status_use_display_name(s1, number, name, expected):
    flight = next(item for item in s1.items if item.id == "FLT-1")
    flight.flight, flight.name = number, name
    card = resolve.vendor_inquiry(s1, flight, NOW, NOW)
    assert card["text"].startswith(f"{expected}은(는) 업체 예약")
    assert card["action"]["text"].startswith(f"[{expected}] 항공편")
    assert card["action"]["item_id"] == "FLT-1"
    assert chat.status_text(s1, flight.id).startswith(f"{expected}:")


def test_hotel_deadline_known_travel_prefers_moving_appointment(s1):
    _travel(s1, 30)
    before = s1.model_dump()
    conflict, found = resolve.for_change(s1, "APT-1", _at("2027-05-24T22:30:00+09:00"), NOW)
    assert conflict.kind == "hotel_deadline"
    assert [(o.id, o.passed, o.vendor) for o in found] == [("A", True, False), ("B", True, True)]
    a = found[0]
    assert a.label == "친구와 저녁 약속을(를) 21:30(으)로 당기기"
    assert a.card["action"] == {"type": "edit_item", "item_id": "APT-1", "changes": {"at": "2027-05-24T21:30:00+09:00"},
                                "revision": 1}
    assert found[1].card["action"]["item_id"] == "HTL-1" and "00:00쯤" in found[1].card["action"]["text"]
    assert s1.model_dump() == before  # 원본 불변


def test_hotel_deadline_unknown_travel_does_not_guess(s1):
    _, found = resolve.for_change(s1, "APT-1", _at("2027-05-24T22:30:00+09:00"), NOW)
    assert [(o.id, o.passed) for o in found] == [("B", True), ("A", False)]
    assert "이동 시간 확인 필요" in found[1].reason and found[1].card is None
    assert "23:30 이후에 도착" in found[0].card["action"]["text"]


def test_rental_closes_options(s1):
    conflict, found = resolve.for_change(s1, "CAR-1", _at("2027-05-24T20:30:00+09:00"), NOW)
    assert conflict.kind == "rental_closes"
    assert [o.label for o in found] == ["픽업 19:40(으)로 문의", "다음 날 09:00 픽업 문의",
                                        "렌터카 취소 문의하고 택시·대중교통으로 이동"]
    assert all(o.card["action"]["type"] == "vendor_request" for o in found)
    assert "05/24 19:00 → 05/24 19:40" in found[0].card["action"]["text"]


def test_overlap_moves_after_other(s1):
    conflict, found = resolve.for_change(s1, "APT-1", _at("2027-05-25T13:30:00+09:00"), NOW)
    assert conflict.kind == "overlap" and conflict.other_id == "TKT-1"
    assert [(o.passed, o.card["action"]["changes"]["at"]) for o in found] == [(True, "2027-05-25T15:00:00+09:00")]


def test_no_conflict_no_options(s1):
    assert resolve.for_change(s1, "APT-1", _at("2027-05-24T21:15:00+09:00"), NOW) == (None, [])


def test_chat_lists_options_and_picks_by_ordinal(s1):
    out = chat.reply("약속 22시 30분으로 바꿔줘", s1, None, NOW)
    assert out["card"]["action"]["type"] == "edit_item"  # 사용자가 말한 변경 카드는 그대로
    assert "① 해솔 스테이에 늦은 체크인 문의 (추천)" in out["card"]["text"]
    assert [o["id"] for o in out["options"]] == ["B", "A"]
    first = chat.reply("첫 번째 걸로", s1, None, NOW, options=out["options"])
    assert first["card"]["action"]["type"] == "vendor_request" and first["llm_calls"] == 0
    second = chat.reply("두 번째로 해줘", s1, None, NOW, options=out["options"])
    assert second["card"] is None and "이동 시간 확인 필요" in second["reply"]
    assert chat.reply("세 번째", s1, None, NOW, options=out["options"])["reply"] == "후보는 2개예요."


def test_ordinal_without_options_is_normal_chat(s1):
    out = chat.reply("환승 2번까지", s1, None, NOW, options=[{"passed": True, "card": {"text": "x"}}])
    assert out["intent"]["kind"] == "option"


def test_api_keeps_options_for_next_message():
    from fastapi.testclient import TestClient
    client = TestClient(api.app)
    client.post("/reset", json={"scenario_id": "S1"})
    first = client.post("/chat", json={"text": "렌터카 픽업 20시 30분으로 바꿔줘"}).json()
    assert "① 픽업 19:40(으)로 문의 (추천)" in first["reply"]
    picked = client.post("/chat", json={"text": "첫 번째 걸로"}).json()
    assert picked["card"]["action"]["type"] == "vendor_request" and "19:40" in picked["card"]["action"]["text"]
    assert client.get("/trip").json()["chat"][-1]["card"]["buttons"] == ["문의 시연", "취소"]
    done = client.post("/chat/confirm", json={"card_id": picked["card"]["card_id"], "ok": True}).json()
    assert done["trip"]["vendor_requests"][-1]["simulated"] is True


def test_not_before_drops_options_earlier_than_arrival(s1):
    """늦는다는 신고(#178): 도착보다 이른 시각의 후보는 탈락. 시각과 무관한 문의·도착 뒤 후보는 그대로."""
    _, found = resolve.for_change(s1, "CAR-1", _at("2027-05-24T20:30:00+09:00"), NOW,
                                  not_before=_at("2027-05-24T20:00:00+09:00"))
    early = next(o for o in found if o.label.startswith("픽업 19:40"))
    assert not early.passed and early.card is None and "도착(20:00)보다 이른 시각" in early.reason
    assert found[0].passed and found[0].label.startswith("다음 날")


def test_self_delay_does_not_recommend_pickup_before_arrival():
    from test_chat import _at as at_hm
    from test_chat import _trip
    out = chat.reply("늦잠 자서 1시간 늦어", _trip(), mode=None, now=at_hm(18, 30))
    assert out["options"][0]["label"].startswith("다음 날") and out["options"][0]["passed"]
    assert not next(o for o in out["options"] if o["label"].startswith("픽업 19:40"))["passed"]
    assert "(추천)" in out["card"]["text"] and "① 다음 날" in out["card"]["text"]


def test_no_car_option_stays_but_after_rental_options(s1):
    """렌터카가 있으면 렌터카를 쓰는 후보를 먼저, 택시·대중교통 후보는 빼지 않고 뒤에(#170, 동현 님 제안)."""
    _, found = resolve.for_change(s1, "CAR-1", _at("2027-05-24T20:30:00+09:00"), NOW)
    taxi = found[-1]
    assert taxi.no_car and taxi.passed and taxi.shift_min == 0  # 덜 옮겨도 렌터카 후보보다 뒤
    assert taxi.card["action"] == {"type": "vendor_request", "item_id": "CAR-1", "text": taxi.card["action"]["text"]}
    assert "예약 취소 문의" in taxi.card["action"]["text"] and "수수료" in taxi.card["action"]["text"]
    _, early = resolve.for_change(s1, "CAR-1", _at("2027-05-25T07:00:00+09:00"), NOW)
    assert early[-1].no_car  # 영업 시작 전 픽업(rental_opens)도 같은 후보
