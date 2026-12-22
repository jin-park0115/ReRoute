"""비행기가 늦어 못 가는 약속의 새 시각 제안과 뒤 약속 함께 옮기기."""
import pytest
from fastapi.testclient import TestClient
from test_ground_rides import AT, delay, rides, session, trip  # noqa: F401
from test_routie import _call, _model, _turn

from reroute import api, trip_history
from reroute.pipeline import reschedule
from reroute.types import Item

DAY = "2027-01-15T"
NOW = AT(DAY + "12:00:00+09:00")


def appt(id, name, at, minutes=60, **extra):
    return Item(id=id, type="appointment", name=name, at=f"{DAY}{at}:00+09:00", duration_min=minutes, **extra)


def delayed(after, *more, until="23:59", located=True, **traveler):
    state = trip(**traveler)
    _, a, h = state.items
    if located:
        a.coords = {"latitude": 33.51, "longitude": 126.52}
    h.checkin_until = f"{DAY}{until}:00+09:00"
    state.items += more
    s = session(state)
    api._process(s, delay(after=f"{DAY}{after}:00+09:00"))
    return s


def times(s):
    return {i.name: f"{AT(i.at):%H:%M}" for i in s["state"].items if i.type == "appointment"}


def card_of(s):
    return s["chat"][-1].get("card") if s["chat"] else None


def moved(s):
    return [(m["item_id"], f"{AT(m['at']):%H:%M}") for m in (card_of(s) or {"action": {"moves": []}})["action"]["moves"]]


@pytest.fixture
def client(monkeypatch, rides):  # noqa: F811
    monkeypatch.setenv("REROUTE_MODE", "cached")
    c = TestClient(api.app)
    c.post("/reset", json={"scenario_id": "S1"})

    def load(s):
        s.pop("instance_id")
        api._S.clear()
        api._S.update({"alerts": [], **s})
        monkeypatch.setattr(api, "_now", lambda s: NOW)
        monkeypatch.setattr(api, "_gmail_news", lambda *a, **k: None)
        return c

    return load


@pytest.mark.parametrize("after,expected", [("20:30", "21:10"), ("19:05", "19:50"), ("21:43", "22:20")])
def test_new_time_is_computed_from_arrival_and_ride(rides, after, expected):  # noqa: F811
    # 도착 + 수하물 20분 + 택시 17분을 10분 단위로 올린 값. 묻기 전에 먼저 제안하고 일정은 그대로 둔다
    s = delayed(after)
    assert moved(s) == [("A", expected)] and times(s) == {"저녁 약속": "19:00"}
    assert f"저녁 약속: 19:00 → {expected}." in s["chat"][-1]["text"]


def test_later_appointments_move_together_in_one_card(rides):  # noqa: F811
    s = delayed("20:30", appt("N", "야시장", "21:30"), appt("C", "카페", "22:15", 30))
    assert moved(s) == [("A", "21:10"), ("N", "22:10"), ("C", "23:10")]
    text = s["chat"][-1]["text"]
    assert text.count("앞 약속이 밀려 함께 옮겨요.") == 2 and text.count("이동 시간을 몰라") == 2  # 장소를 모르는 두 약속


def test_appointment_that_still_fits_stays(rides):  # noqa: F811
    s = delayed("20:30", appt("N", "야시장", "22:30"))
    assert moved(s) == [("A", "21:10")]


def test_ticket_and_must_keep_are_not_moved(rides):  # noqa: F811
    show = Item(id="S", type="ticket", name="공연", at=f"{DAY}21:30:00+09:00", duration_min=60)
    assert moved(delayed("20:30", show)) == [("A", "22:30")]  # 공연이 끝난 뒤로
    s = delayed("20:30", appt("N", "야시장", "21:30"), must_keep=["N"])
    assert moved(s) == [("A", "22:30")]


def test_checkin_deadline_is_not_broken(rides):  # noqa: F811
    s = delayed("21:30", until="23:00")
    assert card_of(s) is None and "체크인 마감(23:00)" in s["chat"][-1]["text"]
    assert "‘저녁 약속 22시 10분으로 바꿔줘’" in s["chat"][-1]["text"]
    assert "‘저녁 약속 22시로 바꿔줘’" in delayed("21:23", until="22:50")["chat"][-1]["text"]


def test_later_appointment_without_room_stays_and_first_reports_why(rides):  # noqa: F811
    # 뒤 약속을 밀면 마감을 넘긴다: 뒤 약속은 제자리에 두고 앞 약속만 못 옮긴다고 알린다
    s = delayed("20:30", appt("N", "야시장", "21:30"), until="22:40")
    assert card_of(s) is None and "야시장" not in s["chat"][-1]["text"] and "옮기지 못했어요" in s["chat"][-1]["text"]


def test_no_offer_when_appointment_is_reachable(rides):  # noqa: F811
    s = delayed("18:20")
    assert s["chat"] == [] and reschedule.find(s["state"]) is None


def test_unknown_ride_is_said_not_invented(rides):  # noqa: F811
    s = delayed("20:30", located=False)
    text = s["chat"][-1]["text"]
    assert card_of(s) is None and "걸리는 시간을 몰라요. 빨라도 20:50 이후예요" in text and "몇 시로 옮길지 말씀해" in text


def test_correction_replaces_the_old_offer(rides):  # noqa: F811
    def news(after, before, hour):
        mail = delay(after=f"{DAY}{after}:00+09:00", before=f"{DAY}{before}:00+09:00", rid=f"fix{hour}")
        return mail.model_copy(update={"occurred_at": AT(f"{DAY}{hour}:00:00+09:00")})

    s = delayed("21:43")
    old = card_of(s)["card_id"]
    api._process(s, news("20:30", "21:43", 10))
    assert moved(s) == [("A", "21:10")] and old not in s["cards"] and len(s["chat"]) == 1
    api._process(s, news("18:10", "20:30", 11))
    assert s["chat"] == []  # 갈 수 있게 됐으면 제안을 닫는다


def test_correction_also_replaces_a_notice_without_card(rides):  # noqa: F811
    s = delayed("22:30", until="23:50")
    assert card_of(s) is None and len(s["chat"]) == 1
    fix = delay(after=f"{DAY}20:30:00+09:00", before=f"{DAY}22:30:00+09:00", rid="fix")
    api._process(s, fix.model_copy(update={"occurred_at": AT(f"{DAY}10:00:00+09:00")}))
    assert moved(s) == [("A", "21:10")] and len(s["chat"]) == 1


def test_cancelled_offer_is_not_repeated(client):
    s = delayed("20:30")
    client(s).post("/chat/confirm", json={"card_id": card_of(s)["card_id"], "ok": False})
    assert reschedule.announce(api._S, NOW) is None


def test_one_approval_changes_all_and_undo_restores_all(client):
    s = delayed("20:30", appt("N", "야시장", "21:30"))
    c = client(s)
    out = c.post("/chat/confirm", json={"card_id": card_of(s)["card_id"], "ok": True})
    assert out.status_code == 200 and times(api._S) == {"저녁 약속": "21:10", "야시장": "22:10"}
    assert "19:00에서 21:10로" in out.json()["reply"] and "21:30에서 22:10로" in out.json()["reply"]
    [trip_history.Change.model_validate({k: v for k, v in e.items()}) for e in api._S["state"].schedule_log]  # 저장 형식
    card = c.post("/chat", json={"text": "마지막 일정 변경 되돌리기"}).json()["card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).status_code == 200
    assert times(api._S) == {"저녁 약속": "19:00", "야시장": "21:30"}


def test_cancel_and_stale_card_change_nothing(client):
    s = delayed("20:30", appt("N", "야시장", "21:30"))
    c, card = client(s), card_of(s)["card_id"]
    next(i for i in api._S["state"].items if i.id == "A").revision += 1  # 그새 하나가 바뀌었다
    assert c.post("/chat/confirm", json={"card_id": card, "ok": True}).status_code == 409
    assert times(api._S) == {"저녁 약속": "19:00", "야시장": "21:30"}
    card = c.post("/chat", json={"text": "늦는 약속 옮겨줘"}).json()["card"]["card_id"]
    assert "취소" in c.post("/chat/confirm", json={"card_id": card, "ok": False}).json()["reply"]
    assert times(api._S) == {"저녁 약속": "19:00", "야시장": "21:30"}


def test_rules_answer_when_agent_is_off(client):
    c = client(delayed("20:30"))
    for text in ("저녁 약속 언제로 옮기면 돼?", "저녁 약속 못 갈 것 같은데 옮겨줘"):
        assert c.post("/chat", json={"text": text}).json()["card"]["action"]["type"] == "move_items"
    for text in ("저녁 약속 22시로 옮겨줘", "저녁 약속 두 시로 바꿔줘", "저녁 약속 옮기지 마", "내일로 약속 옮겨줘", "택시로 바꿔줘"):
        assert reschedule.reply(api._S, text, NOW) is None  # 시각을 말했거나 옮기라는 말이 아니면 기존 경로로


def test_routie_calls_the_tool(rides):  # noqa: F811
    s = delayed("20:30", appt("N", "야시장", "21:30"))
    out = _turn(s, "비행기 늦으니까 저녁 약속 좀 옮겨줘", _model(
        _call("propose_late_moves"), _call("RoutieReply", {"result_ids": ["R1"], "proposal_result_id": "R1"}, "2")))
    assert [m["item_id"] for m in out["card"]["action"]["moves"]] == ["A", "N"]
    assert out["agent"]["tools"] == ["propose_late_moves"]


def test_each_late_appointment_gets_its_own_draft(rides):  # noqa: F811
    s = delayed("21:43", appt("N", "야시장", "21:30"))
    texts = [d["text"] for d in s["steps"][-1]["shown"]["drafts"] if d["kind"] == "late_notice"]
    assert len(texts) == 2 and "저녁 약속" in texts[0] and "야시장" in texts[1]


def test_hotel_already_unreachable_does_not_block(rides):  # noqa: F811
    s = delayed("20:30", until="20:55")
    assert moved(s) == [("A", "21:10")]
