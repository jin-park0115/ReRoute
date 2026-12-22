"""#233 S34: 실제 장소 수치로 지연 → 리무진 승인 → Slack 합의 → 약속 승인까지 이어지는지 확인한다."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_hard import model

from eval.check_scenarios import check_scenario
from eval.grade import grade
from reroute import api
from reroute.agent import agent
from reroute.pipeline import runner, slack_watch
from reroute.tools.alternatives import find_alternatives
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import (
    apply_overrides,
    load_all_scenarios,
    load_scenario_inputs,
    load_trip_state,
)

ROW = next(s for s in load_all_scenarios("dev") if s["scenario_id"] == "S34")


def test_replay_matches_answers(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "make_model", model)
    assert not check_scenario(ROW)
    out = runner.replay("S34", runs_dir=tmp_path)
    result = grade(ROW, out["log"])
    assert result["correct"] and result["at_risk_match"], result
    assert not result["missing_required_citations"] and not result["unsupported_claims"]
    assert out["final_state"].proposals[0].alternative_id == "ALT-LIMO"
    rides = json.loads(out["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["steps"][0]["shown"]["alternatives"]
    assert {a["name"]: a["travel_min"] for a in rides} == {"리무진 버스": 88, "택시": 47}  # 화면이 기본 예제의 80분·50분을 쓰지 않게
    assert sum(line["llm_calls"] for line in out["log"][1:]) == 0  # Slack 대화는 모델을 부르지 않는다


def test_real_names_and_map_positions():
    state, _ = load_scenario_inputs("S34")
    places = {i.id: (i.name, i.location) for i in state.items if i.type != "flight"}
    assert places == {
        "CAR-1": ("제주다움렌터카", "제주특별자치도 제주시 제성1길 75"),
        "APT-1": ("친구와 저녁 약속", "삼미흑돼지 중문점"),
        "HTL-1": ("제주 부영호텔&리조트", "제주특별자치도 서귀포시 중문관광로 222"),
        "TKT-1": ("본태박물관 입장권", "제주특별자치도 서귀포시 안덕면 산록남로762번길 69"),
        "APT-2": ("한담마을 장한철산책로", "제주특별자치도 제주시 애월읍 애월리 2489-3"),
    }
    # 지도에 모두 표시되고 제주 안에 있다
    assert all(33.1 < i.place_coords["latitude"] < 33.6 and 126.1 < i.place_coords["longitude"] < 127
               for i in state.items if i.id in places)


@pytest.mark.parametrize(("budget", "rejected", "pick"), [
    (10000, 0, "ALT-LIMO"), (50000, 0, "ALT-TAXI"), (50000, 1, "ALT-TAXI"), (50000, 2, "ALT-LIMO"),
])
def test_budget_and_rejections_change_the_pick(budget, rejected, pick):
    state, (notice, *_) = load_scenario_inputs("S34")
    state.traveler["max_extra_cost"] = budget
    state.preferences_log = [{"reason": "cost", "count": rejected, "chosen": "ALT-LIMO"}] if rejected else []
    options = find_alternatives(state, propagate_delay(state, notice), {})
    assert options[0].passed and options[0].id == pick
    assert {a.id: a.arrive.strftime("%H:%M") for a in options} == {"ALT-TAXI": "21:37", "ALT-LIMO": "22:18"}


@pytest.mark.parametrize(("lookback", "counts"), [("now", (1, 2, 3, 4)), ("24h", (2, 3, 4))])
def test_ride_then_example_channel_then_meeting(monkeypatch, lookback, counts):
    """실제 그룹 DM은 메시지 날짜가 오늘이라 2027년 약속과 맞지 않는다. 예제 채널이 S34의 대화를 들려준다."""
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "0")
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(agent, "make_model", model)
    monkeypatch.setattr(api.tools_read, "_RECORDS", {})
    monkeypatch.setattr(slack_watch, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))  # 조회는 아래에서 직접 부른다
    with TestClient(api.app) as client:
        assert client.post("/reset", json={"scenario_id": "S34"}).is_success
        session = api._S
        ride, = session["state"].proposals
        assert client.post("/approve", json={"proposal_id": ride.proposal_id}).is_success
        client.post("/slack/watch", json={"action": "select", "value": "제주여행"})
        ticket = client.get("/slack/watch").json()["ticket"]
        assert client.post("/slack/watch", json={"action": "start", "value": ticket, "lookback": lookback}).is_success
        watch = session["slack_watch"]

        def read():
            watch._read(watch.signal, watch.channel, session["state"], watch.started_at, watch.since)
            return watch.count

        for count in counts:
            assert not [n for n in client.get("/slack/watch").json()["notices"] if "card" in n]  # 반대가 남은 동안은 카드가 없다
            assert read() == count
        assert read() == 4  # 대화가 끝나면 더 읽을 것이 없다
        notice, = client.get("/slack/watch").json()["notices"]
        reply = client.post("/chat/confirm", json={"card_id": notice["card"]["card_id"], "ok": True})
    assert reply.status_code == 200, reply.text
    data = reply.json()
    for fact in ("20:45 → 22:40", "리무진 버스", "22:18", "5분 이동 → 05/24 22:23", "17분 여유"):
        assert fact in data["reply"], data["reply"]
    assert data["llm_calls"] == 0
    assert [p.alternative_id for p in session["state"].proposals] == ["ALT-LIMO"]


@pytest.mark.parametrize(("outcome", "slack_first", "pickup", "said"), [
    ("confirmed", False, "2027-05-25T09:00:00+09:00", "09:00"),
    ("confirmed", True, "2027-05-25T09:00:00+09:00", "09:00"),
    ("declined", False, "2027-05-24T19:00:00+09:00", "다른 이동편이 없어요"),
    ("declined", True, "2027-05-24T19:00:00+09:00", "다른 이동편이 없어요"),
    ("timeout", True, "2027-05-24T19:00:00+09:00", "다른 이동편이 없어요"),  # 먼저 재생하면 22:00이 되어 20:45 약속은 못 바꾼다
])
def test_vendor_reply_with_example_channel(monkeypatch, outcome, slack_first, pickup, said):
    """업체 회신과 Slack 합의가 둘 다 반영된다. 택시는 예산을 넘어 차선책으로 나오지 않는다."""
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "0")
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(agent, "make_model", model)
    monkeypatch.setattr(api.tools_read, "_RECORDS", {})
    monkeypatch.setattr(slack_watch, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    with TestClient(api.app) as client:
        assert client.post("/reset", json={"scenario_id": "S34"}).is_success
        session = api._S

        def item(key):
            return next(i for i in client.get("/trip").json()["items"] if i["id"] == key)

        def vendor():
            body = {"request_id": item("CAR-1")["demo_request_id"], "outcome": outcome}
            reply = client.post("/chat/demo-reply", json=body)
            assert reply.is_success and said in reply.json()["reply"], reply.text
            assert client.post("/chat/demo-reply", json=body).status_code == 404  # 같은 요청은 한 번만 재생한다

        def channel():
            client.post("/slack/watch", json={"action": "select", "value": "제주여행"})
            ticket = client.get("/slack/watch").json()["ticket"]
            assert client.post("/slack/watch", json={"action": "start", "value": ticket}).is_success
            watch = session["slack_watch"]
            for _ in range(4):
                watch._read(watch.signal, watch.channel, session["state"], watch.started_at, watch.since)
            notice, = client.get("/slack/watch").json()["notices"]
            reply = client.post("/chat/confirm", json={"card_id": notice["card"]["card_id"], "ok": True})
            assert reply.is_success and "17분 여유" in reply.json()["reply"], reply.text

        assert "demo_request_id" not in item("CAR-1")
        assert client.post("/approve", json={"proposal_id": "first_proposal"}).is_success  # 화면의 승인 버튼이 보내는 값
        assert item("CAR-1")["vendor_status"] == "waiting"
        for step in (channel, vendor) if slack_first else (vendor, channel):
            step()
        assert (item("CAR-1")["vendor_status"], item("CAR-1")["pickup_at"]) == (outcome, pickup)
        assert item("APT-1")["at"] == "2027-05-24T22:40:00+09:00"


@pytest.mark.parametrize("changes", [
    {"alternatives": {}},
    {"alternatives": [{"id": "ALT-TAXI", "name": "택시", "cost": 38500, "transfers": 0}]},
    {"alternatives": [{"id": "ALT-TAXI", "name": "택시", "cost": -1, "transfers": 0, "travel_min": 47}]},
    {"alternatives": [{"id": "A", "name": "택시", "cost": 1, "transfers": 0, "travel_min": 1}] * 2},
    {"legs": [{"from": "FLT-1", "to": "missing", "travel_min": 10}]},
    {"items.HTL-1.place_coords": {"latitude": "33.2", "longitude": 126.4}},
    {"items.HTL-1.place_coords": None},
    {"add_items": [{"id": "APT-2", "type": "appointment", "name": "산책", "at": "2027-05-25T10:30:00+09:00"}]},
])
def test_invalid_lists_are_rejected(changes):
    with pytest.raises(ValueError):
        apply_overrides(load_trip_state().model_dump(mode="json"), changes)
