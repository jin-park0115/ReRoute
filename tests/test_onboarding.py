"""온보딩 취향 저장(#167): POST /options, 완료 표시. 모델을 부르지 않는다."""

import pytest
from fastapi.testclient import TestClient

from reroute.agent import agent
from reroute.api import app

# 화면(frontend/src/services/onboarding.ts)의 카드가 보내는 설정과 나머지 설정
ANSWERS = {"max_extra_cost": 30000, "decide_style": "pick", "buffer_min": 30, "allow_flight_change": False,
           "must_keep": ["APT-1"], "checked_bag": None, "heavy_luggage": False, "can_drive": False,
           "preferred_transport": "limousine", "max_transfers": 2}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")  # 녹화 재생: 하루 호출 상한을 다른 테스트와 나눠 쓰지 않는다
    c = TestClient(app)
    assert c.post("/reset", json={"scenario_id": "S1"}).status_code == 200
    return c


def test_answers_are_saved(client, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("온보딩은 에이전트를 부르지 않는다")
    monkeypatch.setattr(agent, "run", boom)
    before = client.get("/trip").json()
    for name, value in ANSWERS.items():
        r = client.post("/options", json={"name": name, "value": value})
        assert r.status_code == 200 and r.json()["traveler"][name] == value
    after = client.get("/trip").json()
    assert after["traveler"] == {**before["traveler"], **ANSWERS}
    assert {k: v for k, v in after.items() if k != "traveler"} == {k: v for k, v in before.items() if k != "traveler"}


def test_bad_answer_changes_nothing(client):
    before = client.get("/trip").json()
    r = client.post("/options", json={"name": "buffer_min", "value": 10})
    assert (r.status_code, r.json()) == (400, {"error": "여유 시간은 0·15·30분 중 하나예요"})
    assert client.post("/options", json={"name": "seat", "value": "창가"}).status_code == 400
    assert client.get("/trip").json() == before


def test_skip_all_keeps_defaults_until_reset(client):
    before = client.get("/trip").json()
    assert before["onboarded"] is False
    assert client.post("/onboarding/done").json() == {**before, "onboarded": True}  # 건너뛰기만: 나머지는 그대로
    assert client.get("/trip").json()["onboarded"] is True
    client.post("/options", json={"name": "buffer_min", "value": 30})
    assert client.post("/reset").json() == before  # 설문 답과 완료 표시가 같이 처음으로


def test_add_item_by_hand(client, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("직접 추가는 에이전트를 부르지 않는다")
    monkeypatch.setattr(agent, "run", boom)
    before = client.get("/trip").json()
    r = client.post("/items", json={"name": " 카페 ", "at": "2027-05-25T10:00"})
    assert r.status_code == 200
    assert r.json()["trip"]["items"][:-1] == before["items"]  # 기존 일정은 그대로
    new = r.json()["trip"]["items"][-1]
    assert (new["id"], new["name"], new["at"]) == ("USR-1", "카페", "2027-05-25T10:00:00+09:00")

    saved = client.get("/trip").json()
    overlap = client.post("/items", json={"name": "점심", "at": "2027-05-25T13:30"})  # 입장권 14:00과 겹침
    assert overlap.status_code == 400 and "겹쳐서" in overlap.json()["error"]
    assert client.post("/items", json={"name": "어제", "at": "2027-05-23T10:00"}).status_code == 400
    assert client.post("/items", json={"name": "  ", "at": "2027-05-25T17:00"}).status_code == 422
    assert client.get("/trip").json() == saved


def _choose(client, **options):
    for name, value in options.items():
        assert client.post("/options", json={"name": name, "value": value}).status_code == 200
    return client.post("/onboarding/done").json()


@pytest.mark.parametrize("options, best, arrive", [
    ({"max_extra_cost": 10000}, "ALT-LIMO", "22:10"),  # 돈은 아끼고 싶어요
    ({"checked_bag": False, "heavy_luggage": False}, "ALT-LIMO", "22:00"),  # 가볍게 떠나요: 수하물 대기 10분 짧음
    ({"max_extra_cost": 50000, "checked_bag": True, "heavy_luggage": True}, "ALT-TAXI", "21:40"),  # 기본값과 같은 취향
])
def test_taste_changes_pending_proposal(client, monkeypatch, options, best, arrive):
    def boom(*a, **k):
        raise AssertionError("다시 계산은 모델을 부르지 않는다")
    monkeypatch.setattr(agent, "run", boom)
    trip = _choose(client, **options)
    assert [(p["proposal_id"], p["alternative_id"], p["status"]) for p in trip["proposals"]] == [
        ("PRP-EVT-101", best, "pending_approval")]
    top = trip["steps"][0]["shown"]["alternatives"][0]
    assert (top["id"], top["pass"], top["arrive"][11:16]) == (best, True, arrive)


def test_changed_proposal_can_be_approved(client):
    _choose(client, max_extra_cost=10000)
    r = client.post("/approve", json={})
    assert r.status_code == 200 and r.json()["decision"] == "apply_approved"
    assert r.json()["trip"]["proposals"][0]["alternative_id"] == "ALT-LIMO"
    assert next(i for i in r.json()["trip"]["items"] if i["id"] == "CAR-1")["vendor_status"] == "waiting"


def test_same_taste_keeps_same_result(client):
    before = client.get("/trip").json()["steps"][0]["shown"]
    after = _choose(client, buffer_min=0)["steps"][0]  # 계산에 쓰지 않는 값
    assert after["personalized"] == {"budget": 50000, "decide_style": "compare"} and after["shown"] == before  # 다시 계산해도 대안·초안이 같다


def test_no_option_left_cannot_be_approved(client):
    trip = _choose(client, max_extra_cost=0)
    assert trip["proposals"] == []
    assert not any(a["pass"] for a in trip["steps"][0]["shown"]["alternatives"])
    assert client.post("/approve", json={}).status_code == 409


def test_changing_settings_later_recalculates(client):
    """설정 화면도 같은 길을 쓴다: 추천이 없어졌다가도 되돌리면 돌아오고, 직접 넣은 일정은 남는다."""
    at = "2027-05-25T10:00:00"
    assert client.post("/items", json={"name": "카페", "at": at}).status_code == 200
    assert _choose(client, max_extra_cost=0)["proposals"] == []
    trip = _choose(client, max_extra_cost=50000)
    assert [(p["alternative_id"], p["status"]) for p in trip["proposals"]] == [("ALT-TAXI", "pending_approval")]
    assert any(i["name"] == "카페" for i in trip["items"] if "name" in i)
    client.post("/approve", json={})
    trip = _choose(client, max_extra_cost=10000)  # 이미 승인한 방법은 바꾸지 않는다
    assert [(p["alternative_id"], p["status"]) for p in trip["proposals"]] == [("ALT-TAXI", "approved")]


@pytest.mark.parametrize("options, best", [
    ({"preferred_transport": "limousine"}, "ALT-LIMO"),
    ({"preferred_transport": "taxi", "heavy_luggage": False, "checked_bag": False}, "ALT-TAXI"),
    ({"preferred_transport": "public"}, "ALT-TAXI"),  # 환승 한도·무거운 짐 조건이 먼저다
    ({"preferred_transport": "public", "heavy_luggage": False, "max_transfers": 2}, "ALT-BUS"),
])
def test_preferred_transport(client, options, best):
    assert _choose(client, **options)["proposals"][0]["alternative_id"] == best


@pytest.mark.parametrize("buffer_min, warns", [(0, False), (15, False), (30, True)])
def test_buffer_warns_but_does_not_block(client, buffer_min, warns):
    """박물관 14:00, 카페 12:40~13:40 → 사이 20분."""
    _choose(client, buffer_min=buffer_min)
    r = client.post("/items", json={"name": "카페", "at": "2027-05-25T12:40:00"})
    assert r.status_code == 200 and ("사이가 20분" in r.json()["message"]) is warns


def test_delete_own_item_only(client):
    for name, at in (("카페", "2027-05-25T10:00:00"), ("바다", "2027-05-25T12:00:00")):
        assert client.post("/items", json={"name": name, "at": at}).status_code == 200
    r = client.delete("/items/USR-1")
    assert r.status_code == 200 and r.json()["message"] == "카페 일정을 지웠어요."
    assert client.delete("/items/USR-1").status_code == 400  # 이미 지움
    r = client.post("/items", json={"name": "맛집", "at": "2027-05-25T10:00:00"})  # 지운 자리에 다시 넣기
    live = {i["id"]: i["name"] for i in r.json()["trip"]["items"] if i["id"].startswith("USR") and i["status"] != "cancelled"}
    assert live == {"USR-2": "바다", "USR-3": "맛집"}


@pytest.mark.parametrize("type_", ["flight", "hotel", "rental", "ticket"])
def test_real_bookings_cannot_be_deleted(client, type_):
    before = client.get("/trip").json()
    item = next(i["id"] for i in before["items"] if i["type"] == type_)
    r = client.delete(f"/items/{item}")
    assert r.status_code == 400 and "실제 예약" in r.json()["error"]
    assert client.get("/trip").json() == before


def test_must_keep_item_cannot_be_deleted(client):
    client.post("/options", json={"name": "must_keep", "value": ["APT-1"]})
    assert "꼭 지킬 일정" in client.delete("/items/APT-1").json()["error"]


def test_delete_risky_appointment_updates_proposal(client):
    """늦는다고 알린 약속을 지우면 위험과 지각 연락 초안에서 빠지고, 추천은 남는다."""
    trip = client.delete("/items/APT-1").json()["trip"]
    shown = trip["steps"][0]["shown"]
    assert "APT-1" not in shown["impact"]["at_risk"] and "CAR-1" in shown["impact"]["at_risk"]
    assert "late_notice" not in [d["kind"] for d in shown["drafts"]]
    # 다른 일정 변경과 같이 옛 제안은 거둔 기록으로 남고, 새로 계산한 추천만 승인할 수 있다
    assert [p["alternative_id"] for p in trip["proposals"] if p["status"] == "pending_approval"] == ["ALT-TAXI"]
    assert [p["status"] for p in trip["proposals"]] == ["withdrawn", "pending_approval"]
