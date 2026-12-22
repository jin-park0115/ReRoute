"""일정 확정 시나리오 A~F (docs/schedule-sources-scenarios.md): 사용자 입력·예약 메일·변경 메일·업체 회신이
서로 다른 순서와 값으로 올 때 앱 일정을 무엇으로 둘지. 받는 순서를 바꿔도 같은 결과인지 함께 본다."""

from datetime import datetime

import pytest

from reroute.pipeline import booking_sync as bs
from reroute.pipeline.booking_sync import Notice
from reroute.tools import schedule
from reroute.tools.loader import load_trip_state

NOW = datetime.fromisoformat("2027-05-24T12:00:00+09:00")


def t(hhmm: str, day: int = 24) -> datetime:
    return datetime.fromisoformat(f"2027-05-{day}T{hhmm}:00+09:00")


def trip():
    return load_trip_state()


def mail(kind, item_type, title, at=None, sent="11:00", eid=None, **kw):
    return Notice(kind, item_type, title, t(sent), eid or f"EVT-{kind}-{title}-{sent}", at, **kw)


def run(state, provenance, notices, now=NOW):
    """소식을 차례로 판정하고, 카드는 모두 승인했다고 보고 적용한다. (판정 목록, 최종 상태)."""
    actions = []
    for n in notices:
        s = bs.plan(n, state, provenance, now)
        actions.append(s.action)
        if s.action == "merge":
            bs.settle(provenance, s)
        elif s.needs_card:
            new, _ = bs.apply(state, provenance, s, now)
            if new is not None:
                state = new
    return actions, state


def item(state, item_id):
    return next(i for i in state.items if i.id == item_id)


def user_add(state, provenance, name, at, when="10:00"):
    r = schedule.add_item(state, {"name": name, "at": at.isoformat()}, NOW)
    assert r.ok, r.message
    new = r.state.items[-1]
    bs.remember(provenance, new.id, "user", t(when), f"user:{new.id}")
    return r.state, new.id


# ---------- A. 사용자가 먼저 등록 → 나중에 메일 ----------

def test_a1_user_entry_then_same_booking_mail_asks_once_then_becomes_the_booking():
    state, prov = trip(), {}
    state, uid = user_add(state, prov, "제주오름렌트 픽업", t("16:00"))
    n = mail("booking", "rental", "제주오름렌트", t("16:00"), reservation_id="R-7788")
    s = bs.plan(n, state, prov, NOW)
    assert s.action == "same_item" and s.item_id == uid  # 종류(약속↔렌터카)가 달라 자동으로 합치지 않고 묻는다
    new, _ = bs.apply(state, prov, s, NOW)
    assert item(new, uid).added_by == "booking_mail" and prov[uid]["source"] == "email" and prov[uid]["ref"] == "R-7788"
    again = bs.plan(mail("booking", "rental", "제주오름렌트", t("16:00"), sent="11:30", reservation_id="R-7788"),
                    new, prov, NOW)
    assert again.action == "merge"  # 같은 예약 메일이 또 와도 카드는 다시 안 뜬다


def test_a2_user_value_differs_from_the_booking_mail_proposes_the_mail_value():
    state, prov = trip(), {}
    state, uid = user_add(state, prov, "해변 카약 체험", t("16:00"), when="09:00")
    s = bs.plan(mail("booking", "event", "해변 카약 체험", t("15:00"), sent="10:00"), state, prov, NOW)
    assert s.action == "update" and s.value == t("15:00").isoformat()
    assert "앱에서 직접 정한 16:00" in s.text and "15:00" in s.text
    assert item(state, uid).at == t("16:00").isoformat()  # 승인 전에는 그대로


def test_a3_unrelated_booking_mail_asks_to_add_and_conflicts_are_still_checked():
    state, prov = trip(), {}
    s = bs.plan(mail("booking", "hotel", "바다뷰 펜션", t("22:00", 25)), state, prov, NOW)
    assert s.action == "add" and "일정에 추가할까요" in s.text
    new, _ = bs.apply(state, prov, s, NOW)
    added = new.items[-1]
    assert (added.type, added.checkin_until, prov[added.id]["source"]) == ("hotel", t("22:00", 25).isoformat(), "email")


def test_a4_old_mail_after_a_later_user_entry_still_only_proposes():
    """사용자가 14:00에 정한 값 뒤에, 그보다 먼저(10:00) 보낸 예약 메일이 늦게 도착: 사용자 값을 유지하고 메일 값은 제안만."""
    state, prov = trip(), {}
    state, _ = user_add(state, prov, "해변 카약 체험", t("16:00"), when="11:30")
    s = bs.plan(mail("booking", "event", "해변 카약 체험", t("15:00"), sent="10:00"), state, prov, NOW)
    assert s.action == "update" and s.rule == "authority_stale" and "앱에서 직접 정한" in s.text


def test_a5_same_name_other_day_is_a_new_booking():
    state, prov = trip(), {}
    state, _ = user_add(state, prov, "해변 카약 체험", t("16:00"))
    assert bs.plan(mail("booking", "event", "해변 카약 체험", t("16:00", 25)), state, prov, NOW).action == "add"


def test_exact_same_booking_merges_without_a_card():
    state, prov = trip(), {}
    s = bs.plan(mail("booking", "hotel", "해솔 스테이", t("23:00"), reservation_id="H-1"), state, prov, NOW)
    assert s.action == "merge" and not s.needs_card and s.item_id == "HTL-1"


# ---------- B. 메일로 등록 → 사용자 수정 → 다시 메일 ----------

def test_b2_vendor_confirms_the_requested_time():
    state, prov = trip(), {}
    n = bs.update_notice("요청하신 대로 픽업을 20:00으로 변경 완료했습니다.", state, prov, t("13:00"), "EVT-V1",
                         item_id="CAR-1", source="vendor_reply")
    assert (n.kind, n.at) == ("time_change", t("20:00"))
    s = bs.plan(n, state, prov, NOW)
    assert s.action == "update" and "20:00" in s.text
    new, _ = bs.apply(state, prov, s, NOW)
    assert item(new, "CAR-1").pickup_at == t("20:00").isoformat() and prov["CAR-1"]["source"] == "vendor_reply"


def test_b3_vendor_offers_another_time_and_the_booking_stays():
    state, prov = trip(), {}
    n = bs.update_notice("20시는 어렵고 19시 30분은 가능합니다.", state, prov, t("13:00"), "EVT-V2",
                         item_id="CAR-1", source="vendor_reply")
    assert (n.kind, n.at) == ("offer", t("19:30"))
    s = bs.plan(n, state, prov, NOW)
    new, _ = bs.apply(state, prov, s, NOW)
    assert s.action == "offer" and item(new, "CAR-1").pickup_at == t("19:00").isoformat()
    assert new.vendor_requests[-1]["requested"] == t("19:30").isoformat()


def test_b4_vendor_change_mail_without_request():
    state, prov = trip(), {}
    n = bs.update_notice("해솔 스테이 체크인 마감 시각이 22시로 변경되었습니다.", state, prov, t("13:00"), "EVT-H1")
    assert (n.kind, n.at, n.item_id) == ("time_change", t("22:00"), "HTL-1")  # 이름으로 찾은 예약
    s = bs.plan(n, state, prov, NOW)
    assert s.action == "update" and s.item_id == "HTL-1"
    assert bs.update_notice("체크인 안내드립니다.", state, prov, t("13:00"), "EVT-H2") is None  # 대상 없음


# ---------- C. 항공편 재예약 ----------

def test_c6_rebooked_flight_is_swapped_after_approval():
    state, prov = trip(), {}
    n = mail("rebooked", "flight", "KE1209", t("19:10"), flight="KE1207", new_flight="KE1209")
    s = bs.plan(n, state, prov, NOW)
    assert s.action == "rebook" and "KE1209" in s.text
    new, _ = bs.apply(state, prov, s, NOW)
    flight = item(new, "FLT-1")
    assert (flight.flight, flight.arrive) == ("KE1209", t("19:10").isoformat())
    assert bs.plan(mail("rebooked", "flight", "?", None, flight="KE1207"), state, prov, NOW).action == "none"


def test_flight_time_from_a_booking_mail_follows_the_resolver():
    state, prov = trip(), {}
    s = bs.plan(mail("booking", "flight", "KE1207", t("18:30"), flight="KE1207"), state, prov, NOW)
    assert s.action == "update"  # 예약 메일이 다시 와서 도착 시각이 다르다: 제안


# ---------- D. 취소 ----------

def test_d2_vendor_cancel_mail_asks_then_cancels():
    state, prov = trip(), {}
    n = bs.update_notice("해솔 스테이 예약이 취소되었습니다.", state, prov, t("13:00"), "EVT-C1")
    s = bs.plan(n, state, prov, NOW)
    assert s.action == "cancel" and "취소됐다는 메일" in s.text
    new, _ = bs.apply(state, prov, s, NOW)
    assert item(new, "HTL-1").status == "cancelled" and prov["HTL-1"]["status_by"] == "email"


def test_d3_requested_cancel_is_recognized():
    state, prov = trip(), {}
    state.vendor_requests = [{"item_id": "HTL-1", "cancel": True}]
    s = bs.plan(bs.update_notice("예약이 취소 완료되었습니다.", state, prov, t("13:00"), "EVT-C2", item_id="HTL-1"),
                state, prov, NOW)
    assert s.action == "cancel" and s.text.startswith("요청한 취소가 확인됐어요")


@pytest.mark.parametrize("withdrawn_first", [False, True])
def test_d4_cancel_then_withdrawal_restores_but_order_matters_by_sent_time(withdrawn_first):
    state, prov = trip(), {}
    cancel = bs.update_notice("해솔 스테이 예약이 취소되었습니다.", state, prov, t("13:00"), "EVT-C1")
    back = bs.update_notice("해솔 스테이 취소가 철회되어 예약이 유지됩니다.", state, prov, t("14:00"), "EVT-C3")
    assert back.kind == "cancel_withdrawn"
    actions, final = run(state, prov, [back, cancel] if withdrawn_first else [cancel, back])
    # 받는 순서와 상관없이 늦게 보낸 '예약 유지'(14:00)가 이긴다
    assert item(final, "HTL-1").status == "booked"
    assert actions == (["merge", "none"] if withdrawn_first else ["cancel", "restore"])


def test_d1_user_cancelled_appointment_is_never_restored():
    state, prov = trip(), {}
    r = schedule.remove_item(state, "APT-1")
    bs.remember(prov, "APT-1", "user", t("10:00"), "user:APT-1", status_by="user")
    n = bs.update_notice("친구와 저녁 약속 예약이 정상 유지됩니다.", r.state, prov, t("13:00"), "EVT-R1")
    assert bs.plan(n, r.state, prov, NOW).action == "none"


# ---------- E. Slack과 메일 ----------

def test_e1_vendor_mail_confirms_what_the_chat_said():
    """Slack '반납 20시로 미뤘어'는 업체 문의만(#299) → 업체 확정 메일이 오면 그때 제안."""
    state, prov = trip(), {}
    n = bs.update_notice("바른렌터카 제주공항점 픽업 시간을 20:00으로 변경 완료했습니다.", state, prov, t("13:00"), "EVT-V3")
    assert bs.plan(n, state, prov, NOW).action == "update"


# ---------- F. 순서·재수집 ----------

@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_f1_mixed_order_ends_with_the_later_sent_value(order):
    """같은 업체가 13:00에 19:30, 14:00에 20:00으로 변경했다고 보냄. 받는 순서가 섞여도 최종 값은 20:00."""
    state, prov = trip(), {}
    early = mail("time_change", "rental", "바른렌터카 제주공항점", t("19:30"), sent="13:00", eid="EVT-E")
    late = mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), sent="14:00", eid="EVT-L")
    notices = [early, late]
    actions, final = run(state, prov, [notices[i] for i in order])
    assert item(final, "CAR-1").pickup_at == t("20:00").isoformat()
    assert actions == (["update", "update"] if order == (0, 1) else ["update", "none"])  # 늦게 온 옛 소식은 무시


def test_f3_past_schedule_is_not_changed():
    state, prov = trip(), {}
    late = datetime.fromisoformat("2027-05-24T21:00:00+09:00")
    assert bs.plan(mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00")), state, prov, late).action == "none"


def test_f4_new_booking_during_the_trip_asks_to_add():
    state, prov = trip(), {}
    s = bs.plan(mail("booking", "ticket", "한라산 케이블카", t("10:00", 25)), state, prov, NOW)
    assert s.action == "add"
    new, _ = bs.apply(state, prov, s, NOW)
    assert new.items[-1].type == "ticket"


def test_stale_card_is_not_applied():
    state, prov = trip(), {}
    s = bs.plan(mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00")), state, prov, NOW)
    item(state, "CAR-1").revision += 1  # 카드를 띄운 뒤 일정이 바뀌었다
    assert bs.apply(state, prov, s, NOW) == (None, "그새 일정이 바뀌었어요. 최신 알림을 확인해 주세요.")


# ---------- API: 카드·승인·출처 기록 ----------

@pytest.fixture
def session(monkeypatch):
    from fastapi.testclient import TestClient

    from reroute import api

    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(api, "_S", {})
    with TestClient(api.app) as client:
        assert client.post("/reset", json={"scenario_id": "S1"}).is_success
        monkeypatch.setattr(api, "_now", lambda s: NOW)
        yield client, api


def _cards(api):
    return [m["card"] for m in api._S["chat"] if m.get("card") and m["card"]["action"]["type"] == "booking_sync"]


def test_api_card_then_approval_changes_the_booking(session):
    client, api = session
    api._booking_sync(api._S, [mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), source="vendor_reply",
                                    item_id="CAR-1")])
    (card,) = _cards(api)
    assert client.get("/trip").json()["chat"][-1]["card"]["buttons"] == ["앱 일정에 반영", "취소"]
    assert "20:00" in card["text"] and item(api._S["state"], "CAR-1").pickup_at == t("19:00").isoformat()
    r = client.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})
    assert r.status_code == 200 and item(api._S["state"], "CAR-1").pickup_at == t("20:00").isoformat()
    assert api._S["provenance"]["CAR-1"]["source"] == "vendor_reply"
    api._booking_sync(api._S, [mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), source="vendor_reply",
                                    item_id="CAR-1")])
    assert len(_cards(api)) == 1  # 같은 소식(같은 메일 ID)은 다시 묻지 않는다


def test_api_newer_notice_closes_the_older_card(session):
    """H1: 같은 예약의 카드가 둘이면 예전 카드는 닫힌다. 예전 카드를 승인해 옛 값이 들어가지 않는다."""
    client, api = session
    api._booking_sync(api._S, [mail("time_change", "rental", "바른렌터카 제주공항점", t("19:30"), sent="13:00",
                                    eid="EVT-A", item_id="CAR-1")])
    api._booking_sync(api._S, [mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), sent="14:00",
                                    eid="EVT-B", item_id="CAR-1")])
    old, new = _cards(api)
    assert client.post("/chat/confirm", json={"card_id": old["card_id"], "ok": True}).status_code == 404
    assert client.post("/chat/confirm", json={"card_id": new["card_id"], "ok": True}).status_code == 200
    assert item(api._S["state"], "CAR-1").pickup_at == t("20:00").isoformat()


def test_api_not_the_same_booking_then_asks_to_add(session):
    client, api = session
    assert client.post("/items", json={"name": "카약 체험", "at": t("16:00").isoformat()}).is_success
    api._booking_sync(api._S, [mail("booking", "event", "해변 카약 투어", t("16:30"))])
    (card,) = _cards(api)
    assert "같은 예약인가요" in card["text"]
    assert card["buttons"] == ["같은 예약이에요", "다른 예약이에요"]
    r = client.post("/chat/confirm", json={"card_id": card["card_id"], "ok": False})
    assert r.is_success and "추가할까요" in r.json()["reply"]
    follow = _cards(api)[-1]
    assert follow["buttons"] == ["앱 일정에 반영", "취소"]
    assert client.post("/chat/confirm", json={"card_id": follow["card_id"], "ok": True}).is_success
    assert [i.name for i in api._S["state"].items if i.id.startswith("MAIL-")] == ["해변 카약 투어"]


def test_api_user_entry_is_recorded_and_duplicates_are_caught(session):
    client, api = session
    r = client.post("/items", json={"name": "해솔 스테이", "at": t("23:00").isoformat()})  # G1: 메일 예약과 같은 일정
    assert r.status_code == 400 and "이미 있는 일정" in r.json()["error"]
    assert api._S["provenance"]["HTL-1"]["also"] == ["user"]  # H11: 하나만 두고 출처에 둘 다
    r = client.post("/items", json={"name": "렌터카 픽업", "at": t("19:30").isoformat()})  # G2: 비슷한 일정
    assert r.is_success and "바른렌터카 제주공항점(19:00)과 같은 일정인지" in r.json()["message"]
    added = api._S["state"].items[-1]
    assert api._S["provenance"][added.id]["source"] == "user"
    assert client.delete(f"/items/{added.id}").is_success
    assert api._S["provenance"][added.id]["status_by"] == "user"


def test_g3_slack_new_appointment_that_already_exists_is_blocked():
    from reroute.pipeline import slack_cards

    state = trip()
    r = schedule.add_item(state, {"name": "박물관", "at": t("14:00", 25).isoformat()}, NOW)
    assert not r.ok and "이미 있는 일정" in r.message  # 메일로 받은 '제주 박물관 입장권' 14:00과 같다
    # Slack 새 약속은 카드를 만들기 전에 같은 검사를 거친다: 막히면 카드 대신 사유만 보인다
    r = slack_cards._trial(state, None, "new", t("14:00", 25), "박물관", NOW)
    assert not r.ok and "이미 있는 일정" in r.message


# ---------- Gmail: 여행 중 새 예약 메일·재예약 메일 → 소식 ----------

def _gmail_mail(rid, subject, text, sent="11:00"):
    from reroute.pipeline.gmail import Mail
    return Mail(record_id=rid, sender="제주 카약", verified=True, subject=subject, text=text, received_at=t(sent))


def test_personal_booking_notice_uses_only_this_request(monkeypatch):
    from reroute import gmail_api

    mail = _gmail_mail("personal-test", "예약 확정", "장소: 해변 카약\n이용 일시: 5월 25일 16:30")
    other = _gmail_mail("personal-unknown", "예약 확정", "첨부 파일 확인")
    s = {"state": trip(), "instance_id": "test"}
    monkeypatch.setattr(gmail_api, "_airport", lambda s: [])
    monkeypatch.setattr(gmail_api, "_readings", {})
    monkeypatch.setattr(gmail_api.agent, "make_model", lambda *a: pytest.fail("개인 메일 모델 호출"))
    list(gmail_api.news(s, mails=[mail, other]))
    notices = gmail_api.booking_notices(s, "live")
    assert [(n.title, n.at) for n in notices] == [("해변 카약", t("16:30", 25))]
    assert not gmail_api._readings and not s.get("booking_inbox")


def test_new_booking_mail_during_trip_becomes_a_notice(monkeypatch):
    """여행 중 온 새 예약 메일은 예약 카드(#113)와 같은 읽기 결과로 소식이 된다(이미 읽은 메일은 모델을 다시 부르지 않는다)."""
    from reroute import gmail_api
    from reroute.agent import booking_extract as be

    m = _gmail_mail("m-kayak", "[제주 카약] 예약 확정", "제주 성산 해변 카약 투어\n5월 25일 16:30\n예약번호 KY-55")
    def line(v, q):
        return be.Value(value=v, quote=q)

    reading = be.Reading(kind="event", title=line("해변 카약 투어", "제주 성산 해변 카약 투어"),
                         date=line("5월 25일", "5월 25일 16:30"), time=line("16:30", "5월 25일 16:30"),
                         reservation_id=line("KY-55", "예약번호 KY-55"))
    monkeypatch.setitem(gmail_api._readings, m.record_id, reading)
    monkeypatch.setattr(gmail_api.agent, "make_model", lambda mode: pytest.fail("이미 읽은 메일은 모델을 부르지 않는다"))
    s = {"state": trip(), "booking_inbox": [m]}
    (n,) = gmail_api.booking_notices(s, "cached")
    assert (n.kind, n.item_type, n.title, n.at, n.reservation_id) == ("booking", "event", "해변 카약 투어", t("16:30", 25), "KY-55")
    assert bs.plan(n, s["state"], {}, NOW).action == "add"


def test_rebooked_mail_becomes_a_rebook_notice(monkeypatch):
    from reroute import gmail_api
    from reroute.agent import mail_read

    m = _gmail_mail("m-rebook", "항공편 변경 안내", "KE1209편으로 재예약되었습니다. 5월 24일 20:10 도착")
    q = "KE1209편으로 재예약되었습니다. 5월 24일 20:10 도착"
    v = {"flight": mail_read.Value(value="KE1209", quote=q), "arrive": mail_read.Value(value="20:10", quote=q),
         "date": mail_read.Value(value="5월 24일", quote=q)}

    monkeypatch.setattr(gmail_api, "_reader", type("Memo", (), {})())
    gmail_api._reader.memo = {m.record_id: (None, v)}
    n = gmail_api._rebooked(m, trip())
    assert (n.kind, n.flight, n.new_flight, n.at) == ("rebooked", "KE1207", "KE1209", t("20:10"))
    s = bs.plan(n, trip(), {}, NOW)
    assert s.action == "rebook" and "KE1209" in s.text
    new, _ = bs.apply(trip(), {}, s, NOW)
    assert (item(new, "FLT-1").flight, item(new, "FLT-1").arrive) == ("KE1209", t("20:10").isoformat())


# ---------- H. 다시 점검하며 찾은 빈칸 ----------

def test_h2_new_reservation_number_then_old_one_cancelled_is_one_change():
    """업체가 예약번호를 새로 주며 바꿈: 새 예약 확정(20:00) → 예전 예약번호 취소. 취소가 렌터카를 없애지 않는다."""
    state, prov = trip(), {"CAR-1": {"source": "email", "observed_at": t("09:00").isoformat(), "ref": "R-OLD"}}
    actions, final = run(state, prov, [
        mail("booking", "rental", "바른렌터카 제주공항점", t("20:00"), sent="13:00", reservation_id="R-NEW"),
        bs.update_notice("예약번호 R-OLD 예약이 취소되었습니다", state, prov, t("13:01"), "EVT-OLD-CANCEL",
                         item_id="CAR-1")])
    assert actions == ["update", "none"]
    assert item(final, "CAR-1").status == "booked" and item(final, "CAR-1").pickup_at == t("20:00").isoformat()
    assert prov["CAR-1"]["ref"] == "R-NEW" and "R-OLD" in prov["CAR-1"]["old_refs"]


def test_h2_pending_cards_are_merged_into_one():
    old = bs.plan(mail("booking", "rental", "바른렌터카 제주공항점", t("20:00"), sent="13:00", reservation_id="R-NEW"),
                  trip(), {"CAR-1": {"source": "email", "observed_at": t("09:00").isoformat(), "ref": "R-OLD"}}, NOW)
    cancel = bs.plan(mail("cancelled", "rental", "바른렌터카 제주공항점", sent="13:01", item_id="CAR-1",
                          reservation_id="R-OLD"), trip(), {}, NOW)
    verdict, kept = bs.pair(old, cancel, "Asia/Seoul")
    assert verdict == "keep" and kept is old and "취소 메일도 왔어요" in kept.text and kept.extra["old_ref"] == "R-OLD"
    verdict, new = bs.pair(cancel, old, "Asia/Seoul")  # 반대 순서: 취소 카드가 먼저 떠 있었다
    assert verdict == "replace" and new.action == "update"


def test_h2_vendor_cancelled_then_replacement_booking_restores_with_new_time():
    state, prov = trip(), {}
    _, state = run(state, prov, [mail("cancelled", "rental", "바른렌터카 제주공항점", sent="12:10", item_id="CAR-1")])
    assert item(state, "CAR-1").status == "cancelled"
    s = bs.plan(mail("booking", "rental", "바른렌터카 제주공항점", t("20:00"), sent="12:20", reservation_id="R-NEW"),
                state, prov, NOW)
    assert s.action == "restore" and "대신 새 예약" in s.text
    new, _ = bs.apply(state, prov, s, NOW)
    assert item(new, "CAR-1").status == "booked" and item(new, "CAR-1").pickup_at == t("20:00").isoformat()


@pytest.mark.parametrize("app_ref, mail_ref, at, expected", [
    ("H-100", "H-100", "23:00", "none"),  # 취소된 바로 그 예약의 메일
    ("H-100", "H-100", "22:00", "none"),  # 번호가 같으면 시각이 달라도 취소 전의 옛 소식
    (None, None, "23:00", "none"),  # 번호를 모르면 시각까지 같을 때만 원래 예약으로 본다
    (None, None, "22:00", "restore"),  # 번호를 모르고 시각도 다르다: 대체 예약일 수 있어 묻는다
    ("H-100", "H-200", "23:00", "restore"),  # 새 예약번호: 취소보다 먼저 보냈어도 대체 예약
])
def test_h2_booking_mail_sent_before_the_cancellation(app_ref, mail_ref, at, expected):
    """업체 취소(11:00 발송) 뒤에 도착했지만 그보다 먼저 보낸(09:00) 예약 메일: 원래 예약이면 되살리자고 묻지 않는다."""
    state, prov = trip(), {}
    bs.remember(prov, "HTL-1", "email", t("08:00"), "EVT-OLD", app_ref)
    _, state = run(state, prov, [mail("cancelled", "hotel", "해솔 스테이", sent="11:00", item_id="HTL-1")])
    booking = mail("booking", "hotel", "해솔 스테이", t(at), sent="09:00", reservation_id=mail_ref)
    assert bs.plan(booking, state, prov, NOW).action == expected
    later = mail("booking", "hotel", "해솔 스테이", t(at), sent="11:30", reservation_id=mail_ref)
    assert bs.plan(later, state, prov, NOW).action == "restore"  # 취소 뒤에 보낸 확정 메일은 늘 묻는다


def test_h2_late_old_change_mail_does_not_undo_the_replacement_booking():
    """대체 예약(11:30 발송)으로 되살린 뒤, 그보다 먼저 보낸 변경 메일(09:30)이 늦게 와도 옛 값을 묻지 않는다."""
    state, prov = trip(), {}
    bs.remember(prov, "HTL-1", "email", t("09:00"), "EVT-OLD", "H-100")
    actions, state = run(state, prov, [
        mail("cancelled", "hotel", "해솔 스테이", sent="10:00", item_id="HTL-1", reservation_id="H-100"),
        mail("booking", "hotel", "해솔 스테이", t("22:00"), sent="11:30", reservation_id="H-200")])
    assert actions == ["cancel", "restore"]
    old = mail("time_change", "hotel", "해솔 스테이", t("21:00"), sent="09:30", item_id="HTL-1")
    assert bs.plan(old, state, prov, NOW).action == "none"
    newer = mail("time_change", "hotel", "해솔 스테이", t("21:00"), sent="11:45", item_id="HTL-1")
    assert bs.plan(newer, state, prov, NOW).action == "update"  # 더 늦게 보낸 변경은 그대로 묻는다


def test_d4_withdrawal_keeps_the_source_of_the_value():
    """취소 철회 메일은 시각을 말하지 않는다: 되살려도 값의 출처·시각은 원래 메일 그대로."""
    state, prov = trip(), {}
    bs.remember(prov, "HTL-1", "email", t("09:00"), "EVT-OLD")
    actions, _ = run(state, prov, [mail("cancelled", "hotel", "해솔 스테이", sent="10:00", item_id="HTL-1"),
                                   mail("cancel_withdrawn", "hotel", "해솔 스테이", sent="11:00", item_id="HTL-1")])
    assert actions == ["cancel", "restore"]
    assert prov["HTL-1"]["event_id"] == "EVT-OLD" and prov["HTL-1"]["observed_at"] == t("09:00").isoformat()


def test_h2_user_cancelled_then_same_name_booking_is_asked_as_new():
    state, prov = trip(), {}
    r = schedule.add_item(state, {"name": "카약 투어", "at": t("16:00").isoformat()}, NOW)
    uid = r.state.items[-1].id
    gone = schedule.remove_item(r.state, uid).state
    bs.remember(prov, uid, "user", t("11:00"), "user:x", status_by="user", status="cancelled")
    assert bs.plan(mail("booking", "event", "카약 투어", t("17:00"), sent="11:30"), gone, prov, NOW).action == "add"


def test_h3_two_candidates_are_asked_one_by_one_then_add():
    state = trip()
    base = item(state, "APT-1")
    state.items = [i for i in state.items if i.id not in ("CAR-1", "APT-1")] + [
        base.model_copy(update={"id": f"USR-{n}", "name": name, "at": t(at).isoformat()})
        for n, (name, at) in enumerate((("렌터카 픽업 A", "19:00"), ("렌터카 픽업 B", "19:40")), 1)]
    n = mail("booking", "rental", "제주오름렌트", t("19:20"))
    s = bs.plan(n, state, {}, NOW)
    assert s.action == "same_item" and "비슷한 일정이 2개" in s.text and len(s.extra["others"]) == 1
    second = bs.as_new(s, state)
    assert second.action == "same_item" and second.item_id == s.extra["others"][0]
    assert bs.as_new(second, state).action == "add"


def test_h3_two_same_kind_bookings_are_not_picked_automatically():
    state = trip()
    car2 = item(state, "CAR-1").model_copy(update={"id": "CAR-2", "pickup_at": t("19:30").isoformat()})
    state.items.append(car2)
    s = bs.plan(mail("booking", "rental", "바른렌터카 제주공항점", t("19:10")), state, {}, NOW)
    assert s.action == "same_item" and s.extra["others"]


def test_h4_date_change_and_place_change():
    state, prov = trip(), {}
    n = bs.update_notice("예약이 5월 26일 10:00으로 변경되었습니다", state, prov, t("12:30"), "EVT-D", item_id="CAR-1")
    assert n.kind == "time_change" and n.at == t("10:00", 26)
    s = bs.plan(n, state, prov, NOW)
    assert s.action == "update" and "05/26 10:00" in s.text and "05/24 19:00" in s.text
    n = bs.update_notice("하루 연기: 26일로 변경 처리했습니다", state, prov, t("12:31"), "EVT-D2", item_id="CAR-1")
    assert n.at == t("19:00", 26)
    n = bs.update_notice("픽업 장소가 '제주시청 지점'으로 변경되었습니다", state, prov, t("12:40"), "EVT-P", item_id="CAR-1")
    assert (n.kind, n.location) == ("place_change", "제주시청 지점")
    s = bs.plan(n, state, prov, NOW)
    assert s.action == "relocate"
    new, _ = bs.apply(state, prov, s, NOW)
    assert item(new, "CAR-1").location == "제주시청 지점" and item(new, "CAR-1").pickup_at == t("19:00").isoformat()


def test_h5_user_says_they_changed_it_then_vendor_mail_confirms():
    state, prov = trip(), {}
    reply = bs.user_claim("렌터카 20시로 바꿨어 업체랑 통화함", state, prov, NOW)
    assert "업체 확인 메일이 올 때까지 19:00" in reply and item(state, "CAR-1").pickup_at == t("19:00").isoformat()
    assert bs.user_claim("렌터카 20시로 바꿔줘", state, prov, NOW) is None  # 부탁은 기존 업체 요청 흐름
    s = bs.plan(mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), sent="12:30", item_id="CAR-1",
                     source="vendor_reply"), state, prov, NOW)
    assert s.action == "update" and s.text.startswith("말씀하신 20:00 변경이 업체 소식으로 확인됐어요")
    new, _ = bs.apply(state, prov, s, NOW)
    assert item(new, "CAR-1").pickup_at == t("20:00").isoformat() and "claimed" not in prov["CAR-1"]


def test_h6_same_time_different_values_are_not_decided_by_arrival_order():
    for first, second in (("19:30", "20:00"), ("20:00", "19:30")):
        state, prov = trip(), {}
        a = mail("time_change", "rental", "바른렌터카 제주공항점", t(first), sent="13:00", eid="EVT-A", item_id="CAR-1")
        b = mail("time_change", "rental", "바른렌터카 제주공항점", t(second), sent="13:00", eid="EVT-B", item_id="CAR-1")
        verdict, s = bs.pair(bs.plan(a, state, prov, NOW), bs.plan(b, state, prov, NOW), state.tz)
        assert verdict == "conflict" and s.action == "notify" and "업체에 확인" in s.text  # 둘 다 떠 있을 때
        actions, state = run(state, prov, [a, b])
        assert actions == ["update", "notify"] and item(state, "CAR-1").pickup_at == t(first).isoformat()  # 먼저 승인한 뒤


def test_h9_declined_card_is_not_asked_again_by_another_mail(session):
    client, api = session
    api._booking_sync(api._S, [mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), eid="EVT-1",
                                    item_id="CAR-1")])
    (card,) = _cards(api)
    assert client.post("/chat/confirm", json={"card_id": card["card_id"], "ok": False}).is_success
    api._booking_sync(api._S, [mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), sent="11:30",
                                    eid="EVT-2", item_id="CAR-1")])
    assert len(_cards(api)) == 1
    api._booking_sync(api._S, [mail("time_change", "rental", "바른렌터카 제주공항점", t("20:30"), sent="11:40",
                                    eid="EVT-3", item_id="CAR-1")])
    assert len(_cards(api)) == 2  # 다른 값이면 다시 묻는다


def test_h12_whole_trip_shift_is_asked_once(session):
    client, api = session
    api._booking_sync(api._S, [
        mail("time_change", "rental", "바른렌터카 제주공항점", t("19:00", 25), eid="EVT-1", item_id="CAR-1"),
        mail("time_change", "hotel", "해솔 스테이", t("23:00", 25), eid="EVT-2", item_id="HTL-1")])
    cards = [c for c in _cards(api) if c["card_id"] in api._S["booking_suggestions"]]
    assert len(cards) == 1 and "예약 2건이 모두 1일 미뤄졌어요" in cards[0]["text"]
    assert client.post("/chat/confirm", json={"card_id": cards[0]["card_id"], "ok": True}).is_success
    state = api._S["state"]
    assert (item(state, "CAR-1").pickup_at, item(state, "HTL-1").checkin_until) == (
        t("19:00", 25).isoformat(), t("23:00", 25).isoformat())


def test_h12_declined_shift_is_not_asked_again_by_other_mails(session):
    """묶음 카드를 거절하면 부분마다 기억한다(H9): 같은 내용의 다른 메일은 다시 묻지 않고, 값이 다르면 묻는다."""
    client, api = session

    def waiting():
        return [(cid, s.action) for cid, s in api._S["booking_suggestions"].items()]

    def shift(day, tag):
        api._booking_sync(api._S, [
            mail("time_change", "rental", "바른렌터카 제주공항점", t("19:00", day), item_id="CAR-1", eid=f"{tag}-1"),
            mail("time_change", "hotel", "해솔 스테이", t("23:00", day), item_id="HTL-1", eid=f"{tag}-2")])

    shift(25, "first")
    [(card_id, action)] = waiting()
    assert action == "bulk"
    assert client.post("/chat/confirm", json={"card_id": card_id, "ok": False}).is_success
    shift(25, "again")
    assert waiting() == []
    shift(26, "other")
    assert [action for _, action in waiting()] == ["bulk"]


def test_h12_failed_shift_leaves_the_sources_untouched():
    """묶음의 뒤쪽 예약이 이미 지난 시각이면 아무것도 바꾸지 않는다: 일정도, 앞쪽 예약의 출처도."""
    state, prov = trip(), {}
    bs.remember(prov, "HTL-1", "email", t("09:00"), "EVT-OLD")
    parts = [bs.plan(mail("time_change", kind, name, at, item_id=iid), state, prov, NOW) for kind, name, at, iid in (
        ("hotel", "해솔 스테이", t("23:00", 25), "HTL-1"), ("rental", "바른렌터카 제주공항점", t("19:00", 25), "CAR-1"))]
    before = {k: dict(v) for k, v in prov.items()}
    new, text = bs.apply(state, prov, bs.bulk(parts, 1, state), t("20:00", 25))
    assert new is None and "지난 시각" in text and prov == before
    new, _ = bs.apply(state, prov, bs.bulk(parts, 1, state), NOW)
    assert new is not None and prov["HTL-1"]["event_id"] != "EVT-OLD" and prov["CAR-1"]["source"] == "email"


def test_h10_booking_in_someone_elses_name_is_asked_not_dropped():
    """예약자 이름으로 거르지 않는다: 여행 지역·날짜가 맞으면 추가할지 사용자에게 묻는다(동행자 예약일 수 있다)."""
    s = bs.plan(mail("booking", "hotel", "성산 바다 펜션", t("22:00", 25)), trip(), {}, NOW)
    assert s.action == "add" and "추가할까요" in s.text


def test_h13_multi_booking_mail_gets_a_note():
    assert bs.multi_note("가는 편 KE1207 ... 오는 편 KE1210") and bs.multi_note("예약번호 A-1234\n예약번호 B-5678")
    assert bs.multi_note("예약번호 A-1234 어른 2매") is None
    n = mail("booking", "event", "해변 카약 투어", t("16:30"), note=bs.multi_note("왕복 예약"))
    assert "여러 건" in bs.plan(n, trip(), {}, NOW).text


@pytest.mark.parametrize("text,at", [
    ("렌터카 픽업 7시에서 9시로 바꿨어", "09:00"),
    ("렌터카 픽업 19시에서 20시로 바꿨어", "20:00"),
    ("렌터카 픽업 오후 7시에서 오전 9시로 바꿨어", "09:00"),
    ("렌터카 픽업 오전 9시에서 오후 8시 30분으로 바꿨어", "20:30"),
    ("렌터카 19시 예약을 20시로 변경했어", "20:00"),
    ("렌터카 19:00에서 20:30으로 바꿨어", "20:30"),
    ("렌터카 19시에서 20시 반으로 바꿨어", "20:30"),
    ("렌터카 19시에서 20시 변경했어", "20:00"),
    ("렌터카 저녁 8시로 바꿨어", "20:00"),
    ("렌터카 20시로 바꿨어 원래 19시였어", "20:00"),
])
def test_claim_reads_the_new_time_not_the_old_one(text, at):
    provenance = {}
    assert bs.user_claim(text, load_trip_state(), provenance, datetime.fromisoformat("2027-05-24T12:00:00+09:00"))
    assert provenance["CAR-1"]["claimed"]["value"][11:16] == at


def test_h5_chat_route(session):
    client, api = session
    r = client.post("/chat", json={"text": "렌터카 20시로 바꿨어"})
    assert r.is_success and "적어 둘게요" in r.json()["reply"] and r.json()["card"] is None
    assert api._S["provenance"]["CAR-1"]["claimed"]["value"] == t("20:00").isoformat()


def test_h7_unverified_mail_is_never_used(monkeypatch):
    from reroute import gmail_api

    m = _gmail_mail("m-fake", "예약 변경", "바른렌터카 제주공항점 예약이 취소되었습니다").model_copy(update={"verified": False})
    monkeypatch.setattr(gmail_api, "received", lambda: [m])
    s = {"state": trip()}
    list(gmail_api.news(s))
    assert not s.get("booking_notices") and not s.get("booking_inbox")


def test_cancel_mail_with_the_word_booking_is_not_read_as_a_new_booking(monkeypatch):
    from reroute import gmail_api

    m = _gmail_mail("m-cancel", "[바른렌터카] 예약 취소 안내", "바른렌터카 제주공항점 예약이 취소되었습니다")
    monkeypatch.setattr(gmail_api, "received", lambda: [m])
    s = {"state": trip()}
    list(gmail_api.news(s))
    assert [n.kind for n in s["booking_notices"]] == ["cancelled"] and not s.get("booking_inbox")


def test_h8_unreadable_mail_is_retried_three_times(monkeypatch):
    from reroute import gmail_api

    m = _gmail_mail("m-broken", "[제주 카약] 예약 확정", "제주 카약 투어 5월 25일")
    calls = []

    def broken(mode):
        calls.append(mode)
        raise RuntimeError("모델 오류")

    monkeypatch.setattr(gmail_api.agent, "make_model", broken)
    s = {"state": trip(), "booking_inbox": [m]}
    for _ in range(4):
        assert gmail_api.booking_notices(s, "cached") == []
    assert len(calls) == 3 and not s.get("booking_inbox")


# ---------- 개인 Gmail에서 규칙이 못 읽은 메일 안내, 서버 재시작 뒤의 출처·거절 기록 ----------

def _personal_news(monkeypatch, api, mails, **extra):
    """로그인 여행이 받은 메일을 처리하고, 새로 뜬 채팅 문장을 돌려준다."""
    from reroute import gmail_api

    monkeypatch.setattr(gmail_api, "_airport", lambda s: [])
    monkeypatch.setattr(gmail_api.agent, "make_model", lambda *a: pytest.fail("개인 메일 모델 호출"))
    s = api._S
    s.update(gmail=True, instance_id="test", clock="gmail", scenario_time=t("09:00"), **extra)
    before = len(s["chat"])
    api._gmail_news(s, None, mails)
    return [m["text"] for m in s["chat"][before:]]


def test_unread_personal_mail_is_told_once(session, monkeypatch):
    _, api = session
    booking = _gmail_mail("m-new", "바다 카페 예약 확정", "예약이 확정되었습니다. 첨부 파일을 확인하세요.")
    rebook = _gmail_mail("m-rebook", "항공편 안내", "고객님의 KE1207편이 KE1209편으로 바뀌었습니다. 도착 21:00")
    (text,) = _personal_news(monkeypatch, api, [booking, rebook])
    assert "2통" in text and "바다 카페 예약 확정" in text and "항공편 안내" in text
    assert _personal_news(monkeypatch, api, [booking, rebook]) == []
    api._S["gmail_seen"].clear()  # 여행을 다시 열어 같은 메일을 또 받아도
    assert _personal_news(monkeypatch, api, [booking, rebook]) == []


@pytest.mark.parametrize("mail_", [
    _gmail_mail("m-old", "바다 카페 예약 확정", "첨부 파일을 확인하세요.", sent="08:00"),  # 여행을 만들기 전 메일: 만들 때 이미 봤다
    _gmail_mail("m-ad", "가을 특가 안내", "일정 변경 수수료 없이 떠나세요. ZZ1234편 특가"),  # 우리 예약 이야기가 아니다
    _gmail_mail("m-read", "예약 확정", "예약이 확정되었습니다.\n장소: 해변 카약\n이용 일시: 5월 25일 16:30"),  # 읽었다
    _gmail_mail("m-fake", "바다 카페 예약 확정", "첨부 파일을 확인하세요.").model_copy(update={"verified": False}),
])
def test_mail_that_needs_no_unread_notice(session, monkeypatch, mail_):
    _, api = session
    assert not [x for x in _personal_news(monkeypatch, api, [mail_]) if "읽지 못했어요" in x]


def _reopen(session):
    """저장한 여행을 서버를 다시 켠 뒤 여는 것처럼: JSON을 거쳐 일정·예약 기록만 돌아온다."""
    import json

    from reroute.trip_history import Itinerary

    saved = Itinerary.capture({"created_at": NOW, **session}).model_dump_json()
    archive = Itinerary.model_validate(json.loads(saved))
    state = trip()
    archive.restore(state)
    fresh = {"state": state, "chat": [], "cards": {}, "steps": []}
    if archive.bookings:
        archive.bookings.restore(fresh)
    return fresh, saved


def test_restart_keeps_sources_and_declined_cards(session):
    client, api = session
    old = mail("time_change", "rental", "바른렌터카 제주공항점", t("18:30"), sent="09:30", item_id="CAR-1", eid="E-OLD")
    new = mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), sent="11:00", item_id="CAR-1", eid="E-NEW")
    no = mail("time_change", "hotel", "해솔 스테이", t("22:00"), sent="11:10", item_id="HTL-1", eid="E-NO")
    api._booking_sync(api._S, [new])
    ((card_id, _),) = api._S["booking_suggestions"].items()
    assert client.post("/chat/confirm", json={"card_id": card_id, "ok": True}).is_success
    api._booking_sync(api._S, [no])
    ((card_id, _),) = api._S["booking_suggestions"].items()
    assert client.post("/chat/confirm", json={"card_id": card_id, "ok": False}).is_success

    fresh, _ = _reopen(api._S)
    monkey = [old, new, no]  # 다시 열면 최근 메일을 처음부터 다시 읽는다
    api._booking_sync(fresh, monkey)
    assert not fresh.get("booking_suggestions")  # 옛 값도, 거절한 값도 다시 묻지 않는다
    assert item(fresh["state"], "CAR-1").pickup_at == t("20:00").isoformat()
    api._booking_sync(fresh, [mail("time_change", "hotel", "해솔 스테이", t("21:00"), sent="11:20", item_id="HTL-1")])
    assert len(fresh["booking_suggestions"]) == 1  # 새 내용은 묻는다


def test_restart_remembers_reservation_numbers_without_storing_them():
    state, prov = trip(), {}
    bs.remember(prov, "HTL-1", "email", t("09:00"), "EVT-OLD", "H-100")
    s = bs.plan(mail("booking", "hotel", "해솔 스테이", t("22:00"), sent="11:00", reservation_id="H-200"), state, prov, NOW)
    state, _ = bs.apply(state, prov, s, NOW)
    fresh, saved = _reopen({"state": state, "provenance": prov})
    assert "H-100" not in saved and "H-200" not in saved
    again, _ = _reopen(fresh)  # 두 번 저장해도 같은 번호로 알아본다
    for s in (fresh, again):
        def said(kind, ref, at=None, s=s):
            n = mail(kind, "hotel", "바뀐 이름", at, sent="11:30", reservation_id=ref)
            return bs.plan(n, s["state"], s["provenance"], NOW)
        assert said("cancelled", "H-200").action == "cancel"  # 지금 번호
        assert said("time_change", "H-200", t("21:00")).item_id == "HTL-1"
        assert "예전 예약의 취소" in bs.plan(mail("cancelled", "hotel", "해솔 스테이", sent="11:30", item_id="HTL-1",
                                             reservation_id="H-100"), s["state"], s["provenance"], NOW).reason
        notice = bs.update_notice("예약번호 H-200 예약이 취소되었습니다", s["state"], s["provenance"], t("11:30"), "E")
        assert notice and notice.item_id == "HTL-1"


def test_restart_keeps_what_the_user_said_and_cancelled():
    state, prov = trip(), {}
    assert bs.user_claim("렌터카 20시로 바꿨어", state, prov, NOW)
    bs.remember(prov, "HTL-1", "user", t("11:00"), "user:HTL-1@r2", status_by="user", status="cancelled")
    item(state, "HTL-1").status = "cancelled"
    fresh, _ = _reopen({"state": state, "provenance": prov})
    s = bs.plan(mail("time_change", "rental", "바른렌터카 제주공항점", t("20:00"), item_id="CAR-1"),
                fresh["state"], fresh["provenance"], NOW)
    assert "말씀하신 20:00" in s.text
    back = mail("cancel_withdrawn", "hotel", "해솔 스테이", sent="11:30", item_id="HTL-1")
    assert "사용자가 취소한" in bs.plan(back, fresh["state"], fresh["provenance"], NOW).reason


def test_finished_or_untouched_trip_stores_no_booking_record():
    from reroute.trip_history import Itinerary

    base = {"state": trip(), "created_at": NOW}
    assert "bookings" not in Itinerary.capture(base).model_dump(mode="json")
    prov = {}
    bs.remember(prov, "HTL-1", "email", t("09:00"), "EVT-OLD")
    bs.remember(prov, "GONE-1", "email", t("09:00"), "EVT-GONE")
    kept = Itinerary.capture({**base, "provenance": prov}).model_dump(mode="json")["bookings"]
    assert list(kept["sources"]) == ["HTL-1"]
    assert "bookings" not in Itinerary.capture({**base, "provenance": prov, "finish": True}).model_dump(mode="json")
