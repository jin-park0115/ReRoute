"""#135 실제 대화·모델·카카오톡 클라이언트 없이 입력부터 사용자 확인까지 검증한다."""

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from eval.grade import grade
from reroute import api
from reroute.agent.chat import interpret
from reroute.gates.kakao_schedule import Inbox
from reroute.pipeline import runner
from reroute.tools.loader import DATA, load_all_scenarios, load_trip_state

TRIP = "TRIP-JEJU-01"
ROOM = "제주 시연방"
CHATS = DATA / "chats" / "kakao"
NOW = datetime.fromisoformat("2027-05-24T14:59:00+09:00")


def message(text, minute=34):
    return f"2027년 5월 24일 오후 2:{minute}, 가상작성자 : {text}"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(api, "_mode", lambda _: "cached")
    monkeypatch.delenv("REROUTE_PUBLIC", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.setattr(api.chat, "interpret", lambda *a: pytest.fail("대화 조회는 모델을 호출하지 않는다"))
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S22"}).status_code == 200
    return c


def ingest(c, text, via="paste", trip=TRIP):
    return c.post("/kakao/import", json={"trip_id": trip, "room": ROOM, "via": via, "text": text})


def ask(c, q="저녁 몇 시로 정했어?"):
    result = c.post("/chat", json={"text": q})
    assert result.status_code == 200 and result.json()["llm_calls"] == 0
    return result.json()


def decide(c, card, ok=True):
    return c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": ok})


def appointment(c):
    return next(i for i in c.get("/trip").json()["items"] if i["id"] == "APT-1")


@pytest.mark.parametrize("sid", ["S22", "S23", "E39", "E40", "E41"])
def test_offline_replay(sid, tmp_path):
    case = next(s for s in load_all_scenarios("dev" if sid.startswith("S") else "eval") if s["scenario_id"] == sid)
    result = runner.replay(sid, "cached", tmp_path)
    report = grade(case, result["log"])
    assert report["correct"] and not report["unsupported_claims"] and not report["missing_required_citations"]
    assert not any(r["llm_calls"] for r in result["log"])
    record = json.loads(result["path"].with_suffix(".state.json").read_text(encoding="utf-8"))
    assert all("text" not in step["event"] for step in record["steps"])
    if sid == "E41":
        assert all("병원" not in p.read_text(encoding="utf-8") for p in tmp_path.iterdir())


@pytest.mark.parametrize("approve", [True, False])
def test_s22_confirmation_once(client, approve):
    first = ask(client)
    assert "20:00" in first["reply"] and "19:00" in first["reply"] and "카카오톡" in first["reply"]
    cite, = first["citations"]
    assert cite["label"].startswith("카카오톡 · 동행자 ") and cite["label"] in first["reply"]
    assert first["trip"]["chat"][-1]["citations"] == [cite]
    assert first["card"]["action"]["revision"] == 1
    assert "19:00" in appointment(client)["at"]
    assert ask(client)["card"] is None
    assert decide(client, first["card"], approve).status_code == 200
    assert decide(client, first["card"]).status_code == 404
    assert ("20:00" if approve else "19:00") in appointment(client)["at"]
    assert ask(client)["card"] is None
    assert ingest(client, message("저녁 8시로 확정이야")).json()["new_changes"] == 0
    assert ask(client)["card"] is None


def test_flight_lookup_after_kakao_import(client, monkeypatch):
    # S22에 카톡 저녁 약속이 있어도 항공편 조회는 #146의 읽기 전용 카드를 사용한다.
    monkeypatch.setattr(api.chat, "interpret", interpret)
    monkeypatch.setattr(api, "active_booking_cards", lambda *_: [{"flight": "KE9002"}])
    monkeypatch.setattr(api.chat.agent, "make_model", lambda *a, **kw: pytest.fail("카드 조회에 모델 호출"))
    out = ask(client, "저녁에 다른 비행기 언제 있어?")
    assert out["intent"]["kind"] == "booking_card" and out["card"] is None
    assert out["booking_card"]["flight"] == "KE9002"
    assert out["trip"]["chat"][-1]["booking_card"] == out["booking_card"]


def test_import_formats_and_incremental(client):
    client.post("/reset", json={"scenario_id": "S1"})
    def read(name, via):
        return ingest(client, (CHATS / name).read_text(encoding="utf-8"), via).json()

    a = read("pc.txt", "file")
    assert a["new_changes"] == 1 and a["last_read"].endswith("14:32:00+09:00")
    assert read("agent-read.json", "agent-kakao")["new_changes"] == 0
    assert read("mobile.txt", "paste")["new_changes"] == 1
    assert read("mobile.txt", "file")["new_changes"] == 0
    assert "예시" not in str(a) and ROOM not in str(a)
    answer = ask(client, "카톡에서 카페 어디로 정했어?")
    assert "공항 카페" in answer["reply"] and "10:00" in answer["reply"]
    assert answer["card"]["action"]["type"] == "add_item"
    assert decide(client, answer["card"]).status_code == 200
    assert ask(client, "카톡 카페 언제야?")["card"] is None


def test_new_appointment_and_conflict(client):
    client.post("/reset", json={"scenario_id": "S23"})
    assert "공항 카페" in ask(client, "카톡 카페 어디야?")["reply"]
    client.post("/reset", json={"scenario_id": "E39"})
    result = ask(client)
    assert not result["card"] and "확인 필요" in result["reply"]


def test_correction_cancellation_and_stale_card(client):
    old = ask(client)["card"]
    assert ingest(client, message("정정 저녁 9시로 하자")).json()["new_changes"] == 1
    assert decide(client, old).status_code == 404
    corrected = ask(client)
    assert "21:00" in corrected["reply"]
    ingest(client, message("오늘 저녁 취소하자", 35))
    assert decide(client, corrected["card"]).status_code == 404
    cancel = ask(client)["card"]
    assert appointment(client)["status"] != "cancelled"
    assert decide(client, cancel).status_code == 200
    assert appointment(client)["status"] == "cancelled"
    assert client.get("/trip").json()["schedule_log"][-1]["after"] is None
    assert not ask(client)["card"]


def test_cross_trip_sensitive_and_command(client):
    secret = message("010-0000-0000 저녁 9시로 하자")
    assert ingest(client, secret, trip="OTHER").status_code == 400
    for body in (secret, message("렌터카 예약 취소해줘"), message("병원이라 저녁 8시로 하자")):
        reply = ingest(client, body)
        assert reply.json()["new_changes"] == 0
        assert "가상작성자" not in reply.text
    state = api._S["state"]
    assert all(x not in state.model_dump_json() + client.get("/trip").text for x in ("가상작성자", "010-0000", "병원"))
    assert not getattr(state, "vendor_requests", [])
    client.post("/reset", json={"scenario_id": "E41"})
    assert "근거가 없어요" in ask(client, "카톡 저녁 언제야?")["reply"]


@pytest.mark.parametrize("bad", ["not json", '{"ok":true,"command":"send"}', '{"ok":true,"command":"read","data":{}}'])
def test_only_agent_read_accepted(client, bad):
    assert ingest(client, bad, "agent-kakao").status_code == 400


def test_public_server_rejects_all_imports(client, monkeypatch):
    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    assert ingest(client, message("저녁 9시로 하자")).status_code == 403


def test_midnight_alias_and_no_prompt_leak():
    state = load_trip_state()
    box = Inbox(TRIP)
    raw = """----- 2027년 5월 24일 월요일 -----
[가상작성자] [오전 12:01] 이모티콘
[가상작성자] [오전 12:03] 저녁 30분 늦게 보자
예시님이 나갔습니다."""
    result = box.import_text(state, TRIP, ROOM, raw, "file")
    assert "T00:03" in result["last_read"] and "21:15" in result["facts"][0]["when"]
    assert "가상작성자" not in repr(box)
    assert "kakao" not in state.model_dump_json()


@pytest.mark.parametrize("other", ["slack", "email"])
def test_same_change_only_links_evidence(other):
    state, box = load_trip_state(), Inbox(TRIP)
    box.link(other, "APT-1", "2027-05-24T20:00:00+09:00", "changed")
    assert box.import_text(state, TRIP, ROOM, message("저녁 8시로 하자"), "paste")["new_changes"] == 0
    assert box.facts["저녁"].sources == {"kakao", other}
    assert not box.answer("저녁 몇 시?", state, NOW)["card"]


@pytest.mark.parametrize("body", [
    "저녁 8시 어때?", "저녁 8시 확정 아님", "저녁 8시 또는 9시로 하자", "저녁 25시로 하자",
    "오늘 저녁 취소 말고 9시로 하자", "내일 저녁 취소하자", "저녁 8시 확정하지 말자",
])
def test_unclear_or_different_day_never_confirms(body):
    s, box = load_trip_state(), Inbox(TRIP)
    assert box.import_text(s, TRIP, ROOM, message(body), "paste")["new_changes"] == 0
    assert box.answer("카톡 저녁?", s, NOW)["card"] is None


def test_no_room_mixing_or_raw_output(client):
    result = ingest(client, message("정정 저녁 9시로 하자"))
    assert result.status_code == 200
    wrong = client.post("/kakao/import", json={"trip_id": TRIP, "room": "다른방", "via": "paste",
                                                "text": message("정정 저녁 10시로 하자", 35)})
    assert wrong.status_code == 400
    assert "21:00" in ask(client)["reply"]
    assert "다른방" not in wrong.text


def test_real_route_matches_verified_email_or_holds():
    from reroute.tools.loader import load_scenario

    state, box = load_trip_state("S22"), Inbox(TRIP)
    notice = load_scenario("S22")[-1]
    email = notice.model_copy(update={"source": "email", "type": "appointment_changed", "item_id": "APT-1",
                                       "after": datetime.fromisoformat("2027-05-24T20:00:00+09:00")})
    assert box.route(email, state).decision == "hold"
    assert box.route(notice, state).decision == "extract_fact"
    email.sender_verified = True
    assert box.route(email, state).decision == "silent_duplicate"
    assert box.facts["저녁"].sources == {"kakao", "email"}
    assert box.answer("카톡 저녁?", state, NOW)["card"]


def test_latest_relative_change_and_window():
    state, box = load_trip_state("S22"), Inbox(TRIP)
    box.import_text(state, TRIP, ROOM, message("저녁 8시로 확정이야"), "paste")
    box.import_text(state, TRIP, ROOM, message("저녁 30분 늦게 보자", 35), "paste")
    assert "20:30" in box.answer("카톡 저녁?", state, NOW)["reply"]
    box.import_text(state, TRIP, ROOM, message("저녁 7시로 정정하자", 33), "paste")
    assert "20:30" in box.answer("카톡 저녁?", state, NOW)["reply"]


def test_new_confirmation_uses_existing_risk_rules(client):
    client.post("/reset", json={"scenario_id": "S1"})
    ingest(client, message("오늘 저녁 8시로 하자"))
    answer = ask(client)
    assert "20:50" in answer["reply"] and "지각 위험" in answer["reply"]
    assert "20:45" in appointment(client)["at"]


def test_cli_file_and_agent_json(monkeypatch, capsys):
    from reroute.pipeline import kakao

    for name, flag in [("agent-read.json", ["--agent-kakao"]), ("pc.txt", [])]:
        monkeypatch.setattr("sys.argv", ["kakao", "--trip", TRIP, "--room", ROOM, "--file", str(CHATS / name),
                                        "--ask", "저녁 몇 시?", *flag])
        assert kakao.main() == 0
        output = capsys.readouterr().out
        assert "예시 하나" not in output and "예시 둘" not in output
        assert "20:00" in json.loads(output)["answer"]
