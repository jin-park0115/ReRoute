"""개인 Gmail 여행에 선택한 예약의 회신만 표시한다. 메일과 DB는 모두 모의 응답."""

import base64
from datetime import datetime, timedelta
from email.message import EmailMessage
from types import SimpleNamespace

import pytest
import test_trip_memory as memory

from reroute import api, gmail_api, personal_gmail, trip_memory
from reroute.pipeline import vendor_replies as vr
from reroute.pipeline.gmail import parse_mail
from reroute.tools.loader import load_trip_state
from reroute.types import Item

db, personal_inbox = memory.db, memory.personal_inbox
NOW = datetime.fromisoformat("2026-12-21T09:00+09:00")
SENDERS = {"team@example.test": {"label": "업체"}, "other@example.test": {"label": "업체"}}


def raw(subject, body, sender="team@example.test"):
    msg = EmailMessage()
    msg["From"] = sender
    msg["Subject"] = subject
    msg["Date"] = "Mon, 21 Dec 2026 09:00:00 +0900"
    msg["Authentication-Results"] = "mx.google.com; dkim=pass header.i=@example.test"
    msg.set_content(body)
    return msg.as_bytes()


def mail(subject, body, minute=1, sender="team@example.test", thread=""):
    m = parse_mail(raw(subject, body, sender), SENDERS)
    m.received_at = NOW + timedelta(minutes=minute)
    m.thread_key = thread
    return m


@pytest.fixture
def session():
    state = load_trip_state()
    state.items = [
        Item(id="r", type="rental", name="한라렌터카", pickup_at="2027-01-15T11:40:00+09:00"),
        Item(id="d", type="appointment", name="동문 식당", at="2027-01-15T19:00:00+09:00"),
        Item(id="h", type="hotel", name="중문 숙소", checkin_until="2027-01-15T22:00:00+09:00"),
    ]
    seeds = [mail("예약 확정", "예약번호 " + code, 0, thread="thread-" + code)
             for code in ("HL-0115", "DM-1915", "JM-2201")]
    links = vr.links(state, [m.record_id for m in seeds], seeds)
    state.items.append(Item(id="f", type="flight", flight="RR901", arrive="2027-01-15T10:40:00+09:00"))
    state.notified = [{"key": {"trip_id": state.trip_id, "flight": "RR901", "flight_date": "2027-01-15",
                               "after": "2027-01-15T20:40:00+09:00"}}]
    return {"state": state, "vendor_links": links, "gmail": True, "clock": "gmail", "cards": {}, "chat": [], "steps": []}


def test_replies_only_confirmed_change_gets_review(session, monkeypatch):
    monkeypatch.setattr(gmail_api, "_booking_mail", lambda *a, **k: pytest.fail("중복 예약 알림"))
    monkeypatch.setattr(gmail_api, "_airport", lambda s: [])
    rows = [
        mail("한라렌터카 픽업 변경 확인 (HL-0115)", "1월 15일 11:40 픽업을 14:30으로 변경했습니다."),
        mail("한라렌터카 야간 인수 문의 답변 (HL-0115)", "제주공항 20:40 도착 후 야간 인수는 어렵습니다.", 2),
        mail("렌터카 회신", "[ReRoute 모의 상황 · 2027년 1월 15일 17:25 KST] 1월 16일 09:00 픽업 가능합니다. 예약번호 HL-0115입니다.", 3),
        mail("동문 식당 저녁 시간 변경 안내 (DM-1915)", "1월 15일 19:00 두 분 예약은 마지막 주문 시간인 20:00에 마감됩니다. 18:00 또는 18:30 가능합니다."),
        mail("중문 숙소 늦은 체크인 문의 답변 (JM-2201)", "1월 15일 체크인 마감은 22:00입니다."),
        mail("중문 숙소 입실 안내 (JM-2201)", "제주공항 20:40 도착 기준으로 수하물 수령 후 바로 이동하세요.", 2),
    ]
    api._gmail_news(session, None, rows + rows)
    card, = session["booking_suggestions"].values()
    assert card.action == "update" and "14:30" in card.value
    assert "11:40" in session["state"].items[0].pickup_at
    rental, dinner, hotel = vr.summary(session, NOW)
    assert "01/16 09:00 픽업 가능" in str(rental) and "17:25" not in str(rental)
    assert "18:00" in str(dinner) and "18:30" in str(dinner) and "어려워요" in str(dinner)
    assert "80분" in str(hotel) and "수하물·이동 시간 제외" in str(hotel)
    session["state"].notified[-1]["key"]["after"] = "2027-01-15T22:30:00+09:00"
    assert "마감 전 도착 어려움" in str(vr.summary(session, NOW))
    session["cancelled_arrivals"] = {"f"}
    assert "도착 예정" not in str(vr.summary(session, NOW))


@pytest.mark.parametrize("body,sender", [
    ("예약번호 HL-9999 1월 16일 09:00 픽업 가능", "team"),
    ("예약번호 HL-0115 2월 15일 09:00 픽업 가능", "team"),
    ("예약번호 HL-0115 1월 16일 09:00 픽업 가능", "other"),
    ("한라렌터카 1월 16일 09:00 픽업 가능", "team"),
    ("예약번호 HL-0115 예약번호 DM-1915 09:00 픽업 가능", "team"),
    ("감사합니다.\n> 예약번호 HL-0115 1월 16일 09:00 픽업 가능", "team"),
])
def test_wrong_or_quoted_booking(session, body, sender):
    vr.consume(session, mail("한라렌터카 회신", body, sender=sender + "@example.test"))
    assert not vr.summary(session, NOW) and not session.get("booking_notices")


def test_thread_only_and_late_old_offer(session):
    thread = "thread-HL-0115"
    vr.consume(session, mail("Re: 예약", "다음 날 09:00 픽업 가능", 2, thread=thread))
    assert "01/16 09:00" in str(vr.summary(session, NOW))
    vr.consume(session, mail("렌터카 회신", "예약번호 XX-9999 10:00 픽업 가능", 3, thread=thread))
    vr.consume(session, mail("렌터카 회신", "09:00 인수는 불가합니다.", 4, thread=thread))
    vr.consume(session, mail("렌터카 회신", "11:00 인수 가능", 1, thread=thread))
    assert "요청 불가" in str(vr.summary(session, NOW)) and "픽업 가능" not in str(vr.summary(session, NOW))


def test_restored_vendor_query(db, personal_inbox, monkeypatch):
    rows, flags = db
    flags["rental"] = "예약번호 HL-0115"
    c = memory.start()
    memory.gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    cards = c.get("/bookings", params=dates).json()["cards"]
    created = c.post("/trip", json={"selected": {card["id"]: {} for card in cards}, **dates}).json()
    uid = c.headers["X-Trip-Id"] = created["instance_id"]
    assert rows[uid]["itinerary"]["vendor_links"]
    assert "HL-0115" not in str(rows[uid]["itinerary"])
    trip_memory._active.clear()
    memory.trip(c)
    calls = []
    get = personal_gmail._get

    def fake(client, path, **params):
        if path == "messages":
            calls.append(params["q"])
            return {"messages": [{"id": "reply"}]} if "입실" in params["q"] else {}
        if path == "messages/reply":
            data = raw("렌터카 회신", "예약번호 HL-0115 1월 16일 09:00 픽업 가능합니다.", "air@example.test")
            return {"raw": base64.urlsafe_b64encode(data).decode(), "internalDate": "1797811800000"}
        return get(client, path, **params)

    monkeypatch.setattr(personal_gmail, "_get", fake)
    data = memory.trip(c)
    assert len(calls) == 2 and "결항" in calls[0] and "회신" in calls[1]
    assert "01/16 09:00" in str(data["vendor_replies"])
    assert "HL-0115" not in str(data) and "HL-0115" not in str(rows[uid]["itinerary"])


def test_four_extra_replies_across_pages_only_for_selected_vendors():
    updates = [f"change{i}" for i in range(10)]
    replies = ["night", "tomorrow", "late", "checkin"]
    queries = []

    def page(q, **kw):
        queries.append(q)
        if "입실" in q:
            assert "from:team@example.test" in q and "subject:회신" in q and "subject:답변" in q
            return {"messages": [{"id": mid} for mid in [updates[8], *replies]]}
        if not kw.get("pageToken"):
            return {"messages": [{"id": mid} for mid in updates[:6]], "nextPageToken": "older"}
        return {"messages": [{"id": mid} for mid in updates[6:]]}

    def read(seen, vendors):
        poll = personal_gmail.NewsPoll(frozenset(personal_gmail.record_id("a", mid) for mid in seen), vendors=vendors)
        return list(personal_gmail._batches(page, "a", poll, SENDERS))

    first = read([], True)
    assert first == [(mid, False) for mid in updates[:8]]
    assert not any("입실" in q for q in queries)
    second = read(updates[:8], True)
    assert second == [(mid, False) for mid in updates[8:]] + [(mid, True) for mid in replies]
    assert not read(updates + replies, True)
    queries.clear()
    assert not read(updates, False)
    assert not any("입실" in q for q in queries)


def test_secondary_lookup_failure_keeps_flight_news():
    def page(q, **kw):
        if "입실" in q:
            raise ValueError("잘못된 페이지")
        return {"messages": [{"id": "delay"}]}

    poll = personal_gmail.NewsPoll(frozenset(), vendors=True)
    assert list(personal_gmail._batches(page, "a", poll, SENDERS)) == [("delay", False)]


def test_flight_mail_has_priority_and_extra_query_is_read_only(session, monkeypatch):
    monkeypatch.setattr(gmail_api, "_airport", lambda s: [])
    message = mail("Re: 체크인 문의 답변", "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경")
    event, = gmail_api.news(session, mails=[message])
    assert event.type == "flight_arrival_changed"
    message.reply_only = True
    assert not list(gmail_api.news(session, mails=[message]))
    assert not session.get("booking_notices")


def test_old_thread_confirmation_does_not_replace_latest(session):
    for minute, clock in [(4, "14:30"), (1, "12:20")]:
        vr.consume(session, mail("렌터카 회신 (HL-0115)", f"1월 15일 {clock}으로 변경했습니다.", minute))
    only, = session["booking_notices"]
    assert only.at.strftime("%H:%M") == "14:30"


def test_thread_dates_and_quote_boundaries(session):
    reply = mail("Re: 중문 숙소 (JM-2201)", "수하물 수령 후 이동해 주세요.\n  > 23:00으로 변경했습니다.")
    vr.consume(session, reply)
    assert "이용 안내" in str(vr.summary(session, NOW)) and not session.get("booking_notices")
    vr.consume(session, mail("렌터카 회신 (HL-0115)", "다음 날\n09:00 픽업 가능합니다.", 2))
    assert "01/16 09:00" in str(vr.summary(session, NOW))
    vr.consume(session, mail("렌터카 회신 (HL-0115)", "1월 32일 10:00 픽업 가능합니다.", 3))
    assert "10:00" not in str(vr.summary(session, NOW))


def test_rejected_sender_and_duplicate_refs(session):
    from reroute.pipeline.vendor_replies import Link

    row = mail("렌터카 회신 (HL-0115)", "1월 16일 09:00 픽업 가능")
    for field in ("verified", "signed"):
        vr.consume(session, row.model_copy(update={field: False}))
    assert not vr.summary(session, NOW)
    session["vendor_links"]["d"] = Link(received=NOW, ref=vr._key("d", row, "HL-0115"), thread="")
    vr.consume(session, row)
    assert not vr.summary(session, NOW)


@pytest.fixture
def receive(session, monkeypatch):
    monkeypatch.setattr(gmail_api, "_airport", lambda s: [])
    monkeypatch.setattr(api, "_now", lambda s: NOW)
    return lambda *rows: api._gmail_news(session, None, list(rows))


@pytest.mark.parametrize("wording", [
    "14시 30분으로 변경했습니다", "오후 2시 30분으로 변경했습니다", "오후 2:30으로 변경했습니다",
    "14:30으로 변경하였습니다", "14:30으로 변경 처리되었습니다", "14:30으로 변경됩니다",
])
def test_confirmed_pickup_formats(session, receive, wording):
    receive(mail("한라렌터카 회신 (HL-0115)", "픽업을 " + wording))
    card, = session["booking_suggestions"].values()
    assert card.item_id == "r" and card.action == "update" and "14:30" in card.value


@pytest.mark.parametrize("wording", [
    "변경했는지 확인 중입니다", "변경 완료 전입니다", "변경 완료하려면 회신해 주세요",
    "변경됐다는 안내는 잘못 나간 것입니다",
])
def test_tentative_pickup_never_becomes_confirmation(session, receive, wording):
    receive(mail("한라렌터카 변경 안내 (HL-0115)", "픽업을 14:30으로 " + wording))
    assert not session["cards"] and vr.summary(session, NOW)


def test_place_and_unlinked_changes_reach_booking_sync(session, receive):
    receive(mail("한라렌터카 회신 (HL-0115)", "픽업 장소가 신제주점으로 변경되었습니다"))
    place, = session["booking_suggestions"].values()
    assert place.action == "relocate" and place.extra["location"] == "신제주점"
    receive(mail("한라렌터카 회신", "한라렌터카 픽업 시간을 11:40에서 14:30으로 변경했습니다", 2))
    card, = session["booking_suggestions"].values()
    assert card.action == "update" and "14:30" in card.value


def test_unlinked_korean_time_and_quoted_time(session, receive):
    receive(mail("한라렌터카 회신", "한라렌터카 픽업을 오후 2시 30분으로 변경했습니다."))
    card, = session["booking_suggestions"].values()
    assert "14:30" in card.value
    receive(mail("한라렌터카 회신", "감사합니다.\n> 15:30으로 변경했습니다.", 2))
    assert list(session["booking_suggestions"].values()) == [card]


def test_unread_reaches_regular_mail_handler(session, receive, monkeypatch):
    calls = []
    monkeypatch.setattr(gmail_api, "_booking_mail", lambda s, mail, *a, **kw: calls.append(mail.record_id))
    unread = mail("한라렌터카 변경 안내 (HL-0115)", "픽업 시간이 바뀌었습니다.")
    receive(unread, unread)
    assert calls == [unread.record_id]


@pytest.mark.parametrize("change,gap", [("23:00으로 연장했습니다", "140분"), ("20:00으로 변경되었습니다", "도착 어려움")])
def test_hotel_cutoff_change(session, receive, change, gap):
    receive(mail("중문 숙소 회신 (JM-2201)", "체크인 마감은 22:00입니다"))
    assert "80분" in str(vr.summary(session, NOW))
    receive(mail("중문 숙소 회신 (JM-2201)", "체크인 마감이 22:00에서 " + change, 2))
    assert gap in str(vr.summary(session, NOW)) and "80분" not in str(vr.summary(session, NOW))
    card, = session["booking_suggestions"].values()
    assert card.item_id == "h" and card.action == "update" and change[:5] in card.value
    assert "22:00" in session["state"].items[2].checkin_until


@pytest.mark.parametrize("denial", [
    "14:30 변경 불가 및 16:00 가능",
    "14:30으로 변경해 드릴 수 없습니다. 대신 16:00 가능합니다.",
    "앞서 확정한 픽업 시간으로는 변경이 불가합니다. 대신 16:00 가능합니다.",
])
def test_denial_closes_card_and_rejects_stale_approval(session, receive, monkeypatch, denial):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(api, "_S", session)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    client = TestClient(api.app)
    receive(mail("한라렌터카 회신 (HL-0115)", "14:30으로 변경했습니다."))
    cid, = session["booking_suggestions"]
    old, card = session["booking_suggestions"][cid], session["cards"][cid]
    receive(mail("한라렌터카 회신 (HL-0115)", denial, 2))
    assert not session["cards"] and not session["booking_suggestions"]
    assert all(not m.get("card") for m in session["chat"])
    assert "16:00" in str(vr.summary(session, NOW))
    session["gmail"] = False  # 요청 시작 시 재조회 없이 승인 자체의 방어도 확인한다.
    body = {"card_id": cid, "ok": True}
    assert client.post("/chat/confirm", json=body).status_code == 404
    session["booking_suggestions"][cid], session["cards"][cid] = old, card
    assert client.post("/chat/confirm", json=body).status_code == 409
    assert "11:40" in session["state"].items[0].pickup_at


@pytest.mark.parametrize("order", ["one", "reverse", "separate"])
@pytest.mark.parametrize("denial", ["14:30 변경 불가 및 16:00 가능", "앞서 확정한 픽업 시간으로는 변경이 불가합니다."])
def test_denial_wins_over_older_mail(session, receive, order, denial):
    accepted = mail("한라렌터카 회신 (HL-0115)", "14:30으로 변경했습니다.")
    denied = mail("한라렌터카 회신 (HL-0115)", denial, 2)
    if order == "separate":
        receive(denied)
        receive(accepted)
    else:
        receive(*([accepted, denied] if order == "one" else [denied, accepted]))
    assert not session["cards"]
    receive(mail("한라렌터카 회신 (HL-0115)", "14:30으로 변경 확정했습니다.", 3))
    assert len(session["cards"]) == 1


@pytest.mark.parametrize("wording", [
    "변경해 주세요.", "변경을 원하시면 답장해 주세요.", "변경했으면 합니다.",
    "변경했다가 11:40으로 돌려놓았습니다.",
])
@pytest.mark.parametrize("linked", [True, False])
def test_change_request_cannot_become_a_card(session, receive, wording, linked):
    subject = "한라렌터카 회신 (HL-0115)" if linked else "한라렌터카 변경 안내"
    receive(mail(subject, "한라렌터카 픽업을 14:30으로 " + wording))
    assert not session["cards"] and not session["booking_suggestions"]
    assert "11:40" in session["state"].items[0].pickup_at


@pytest.mark.parametrize("subject,firm,limit,clock", [
    ("중문 숙소 회신 (JM-2201)", "체크인 마감을 23:00으로 연장했습니다.", "23:00 이후 입실은 불가합니다.", "23:00"),
    ("한라렌터카 회신 (HL-0115)", "픽업을 14:30으로 변경했습니다.", "14:30 이전 방문은 어렵습니다.", "14:30"),
    ("한라렌터카 회신 (HL-0115)", "픽업을 14:30으로 변경했습니다.", "14:30보다 늦으면 인수가 어렵습니다.", "14:30"),
    ("한라렌터카 회신 (HL-0115)", "픽업을 14:30으로 변경했습니다.", "이미 확정된 픽업 시간은 추가 변경이 불가합니다.", "14:30"),
])
@pytest.mark.parametrize("separate", [False, True])
def test_boundary_is_not_denial(session, receive, subject, firm, limit, clock, separate):
    if separate:
        receive(mail(subject, firm))
        receive(mail(subject, limit, 2))
    else:
        receive(mail(subject, firm + " " + limit))
    card, = session["booking_suggestions"].values()
    assert clock in card.value
    assert "요청 불가" not in str(vr.summary(session, NOW))


@pytest.mark.parametrize("hour,date,gap", [
    ("00:30", "01-16", "230분"), ("1월 16일 00:30", "01-16", "230분"),
    ("1월 15일 00:30", "01-15", "도착 어려움"),
])
def test_hotel_cutoff_rollover(session, receive, hour, date, gap):
    receive(mail("중문 숙소 회신 (JM-2201)", f"체크인 마감을 {hour}으로 연장했습니다."))
    card, = session["booking_suggestions"].values()
    assert f"{date}T00:30" in card.value
    assert gap in str(vr.summary(session, NOW))


@pytest.mark.parametrize("clock,gap", [("23:00", "140분"), ("00:30", "230분")])
@pytest.mark.parametrize("reverse", [False, True])
def test_withdrawn_hotel_extension(session, receive, clock, gap, reverse):
    subject = "중문 숙소 회신 (JM-2201)"
    accepted = mail(subject, f"체크인 마감을 22:00에서 {clock}으로 연장했습니다.")
    denied = mail(subject, f"{clock}까지 연장은 불가합니다.", 2)
    for row in ([denied, accepted] if reverse else [accepted, denied]):
        receive(row)
    assert not session["cards"]
    summary = str(vr.summary(session, NOW))
    assert gap not in summary and "도착 어려움" not in summary and "마감" in summary and "확인" in summary
    receive(mail(subject, f"체크인 마감을 {clock}으로 연장했습니다. 재확정입니다.", 3))
    assert len(session["cards"]) == 1 and gap in str(vr.summary(session, NOW))


@pytest.mark.parametrize("wording,expected", [("저녁 8시", "20:00"), ("2:30 PM", "14:30")])
def test_vendor_daypart(session, receive, wording, expected):
    receive(mail("한라렌터카 회신 (HL-0115)", f"픽업을 {wording}으로 변경했습니다."))
    card, = session["booking_suggestions"].values()
    assert expected in card.value


@pytest.mark.parametrize("wording", [
    "변경 요청에 따라 픽업 시간을 14:30으로 변경했습니다.",
    "변경 신청하신 픽업 시간을 14:30으로 변경 완료했습니다.",
])
@pytest.mark.parametrize("linked", [False, True])
def test_confirmed_after_request(session, receive, wording, linked):
    receive(mail("한라렌터카 회신" + (" (HL-0115)" if linked else ""), wording))
    card, = session["booking_suggestions"].values()
    assert card.item_id == "r" and "14:30" in card.value


def test_confirmed_location_after_request(session, receive):
    receive(mail("한라렌터카 회신 (HL-0115)", "변경 요청에 따라 픽업 장소가 신제주점으로 변경되었습니다."))
    card, = session["booking_suggestions"].values()
    assert card.action == "relocate" and card.extra["location"] == "신제주점"


@pytest.mark.parametrize("proposal", [
    "으로 연장 가능합니다", "으로 연장할 수 있습니다", "으로 연장할까요",
    "까지 연장해 드릴 수 있습니다", "까지 연장해 드릴까요", "까지 연장해드릴 수 있어요",
    "까지 연장도 가능합니다", "까지 연장 도와드릴 수 있습니다", "까지 늦춰 드릴 수 있습니다",
])
def test_optional_extension_is_not_a_deadline(session, receive, proposal):
    subject = "중문 숙소 회신 (JM-2201)"
    receive(mail(subject, "체크인 마감은 22:00입니다."))
    receive(mail(subject, f"체크인 마감을 23:00{proposal}. 원하시면 회신해 주세요.", 2))
    text = str(vr.summary(session, NOW))
    assert "23:00 입실 가능 · 업체 확정 필요" in text and "80분" in text
    assert "140분" not in text and not session["cards"]


@pytest.mark.parametrize("denial", [
    "까지 연장해 드릴 수 없습니다", "으로 변경해 드릴 수 없습니다", "까지 연장해드리지 못합니다",
    "까지 연장해 드릴 수 없어요", "까지 늦춰 드릴 수 없습니다", "까지 연장이 될 수 없습니다",
])
def test_hotel_denial_preserves_actual_deadline(session, receive, denial):
    subject = "중문 숙소 회신 (JM-2201)"
    receive(mail(subject, "체크인 마감은 22:00입니다."))
    receive(mail(subject, f"체크인 마감을 23:00{denial}.", 2))
    text = str(vr.summary(session, NOW))
    assert "23:00 요청 불가" in text and "22:00" in text and "80분" in text
    assert "140분" not in text and "업체 확정 필요" not in text and not session["cards"]


@pytest.mark.parametrize("wording", [
    "연장 가능한지 확인 중입니다", "연장 가능 여부를 검토 중입니다", "연장할 수 있는지 확인하고 있습니다",
    "연장 가능한지 확인 후 연락드리겠습니다", "연장 가능 여부를 확인해 보겠습니다",
    "연장이 가능한지 알아보고 있습니다", "연장할 수 있는지 문의 중입니다", "연장 여부는 확인 중입니다",
    "연장 가능 시간을 검토 중입니다",
])
def test_pending_extension_is_not_available(session, receive, wording):
    subject = "중문 숙소 회신 (JM-2201)"
    receive(mail(subject, "체크인 마감은 22:00입니다."))
    receive(mail(subject, "23:00까지 연장 가능합니다.", 2))
    receive(mail(subject, f"체크인 마감을 23:00까지 {wording}.", 3))
    text = str(vr.summary(session, NOW))
    assert "23:00" in text and "업체 확인 중" in text and "입실 가능" not in text
    assert "80분" in text and "140분" not in text and not session["cards"]
    receive(mail(subject, "확인 결과 23:00까지 연장 가능합니다.", 4))
    assert "입실 가능" in str(vr.summary(session, NOW)) and "업체 확인 중" not in str(vr.summary(session, NOW))


@pytest.mark.parametrize("subject,body,key,clock", [
    ("한라렌터카 회신 (HL-0115)", "픽업을 14:30으로 변경했으며 결제는 확인 중입니다.", "r", "14:30"),
    ("중문 숙소 회신 (JM-2201)", "체크인 마감은 23:00까지 연장 완료되었고 조식 변경은 확인 중입니다.", "h", "23:00"),
])
def test_confirmed_time_before_unrelated_pending_clause(session, receive, subject, body, key, clock):
    receive(mail(subject, body))
    assert "업체 확인 중" not in str(vr.summary(session, NOW))
    suggestion, = session["booking_suggestions"].values()
    assert suggestion.item_id == key and clock in suggestion.value
    assert "11:40" in session["state"].items[0].pickup_at
    assert "22:00" in session["state"].items[2].checkin_until


@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("wording", [
    "변경했으니 늦지 않게 와 주세요", "변경했으며 도착이 늦을 경우 연락 주세요",
    "변경했으며 요청하신 카시트도 준비했습니다", "변경했으며 결제는 확인 중입니다",
    "변경했습니다. 결제 조건은 기존과 동일합니다",
    "변경했습니다. 잔금은 현장에서 결제해야 하며 기존 요금이 유지됩니다",
    "변경했습니다. 결제는 방문 시 해야 하며 확정된 금액은 5만원입니다",
])
def test_pickup_confirmation_with_unrelated_instructions(session, receive, linked, wording):
    subject = "한라렌터카 회신" + (" (HL-0115)" if linked else "")
    receive(mail(subject, f"픽업을 14:30으로 {wording}."))
    change, = session["booking_suggestions"].values()
    assert change.action == "update" and change.item_id == "r" and "14:30" in change.value
    assert len(session["cards"]) == 1
    assert "11:40" in session["state"].items[0].pickup_at


@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("wording", [
    "변경했으며 결제가 안 되면 원래 시각으로 돌아갑니다",
    "변경했고 결제 실패 시 기존 시간으로 복구됩니다",
    "변경했습니다. 미입금 시 변경이 취소됩니다",
    "변경했습니다. 잔금을 결제해야 예약이 확정됩니다",
    "변경했습니다. 잔금을 결제해야 변경된 시각이 유지됩니다",
    "변경했습니다. 다만 업체 승인 대기 중입니다",
    "변경했습니다. 아직 확정은 아닙니다",
    "변경했습니다. 아직 확정이 아닙니다",
    "변경했습니다. 아직 확정된 것은 아닙니다",
    "변경했습니다. 다만, 아직 최종 확정된 건 아니에요",
    "변경했습니다.\n확정된 것이 아닙니다",
    "변경했습니다. 아직 확정되지 않았습니다",
    "변경했으며 요청하신 카시트도 준비했으나 아직 확정은 아닙니다",
    "변경했으며 아직 확정은 아닙니다", "변경했고 업체 승인은 확인 중입니다",
    "변경했고 확정 여부는 확인 중입니다", "변경했으며 이 변경은 취소되었습니다",
    "변경했으며 최종 승인 대기 중입니다", "변경했고 아직 확정되지 않았습니다",
])
def test_followup_qualifies_the_time_change(session, receive, wording, linked):
    subject = "한라렌터카 회신" + (" (HL-0115)" if linked else "")
    receive(mail(subject, f"픽업을 14:30으로 {wording}."))
    assert not session["cards"] and not session["booking_suggestions"]
    assert "11:40" in session["state"].items[0].pickup_at


@pytest.mark.parametrize("linked", [True, False])
def test_no_cancellation_does_not_deny_confirmed_time(session, receive, linked):
    subject = "한라렌터카 회신" + (" (HL-0115)" if linked else "")
    receive(mail(subject, "픽업을 14:30으로 변경했으며 취소는 불가합니다."))
    assert "요청 불가" not in str(vr.summary(session, NOW))
    suggestion, = session["booking_suggestions"].values()
    assert suggestion.action == "update" and "14:30" in suggestion.value


@pytest.mark.parametrize("reverse", [False, True])
def test_pending_extension_and_current_deadline_in_same_mail(session, receive, reverse):
    subject = "중문 숙소 회신 (JM-2201)"
    lines = ["현재 체크인 마감은 22:00입니다.", "23:00까지 연장 가능한지 확인 중입니다."]
    receive(mail(subject, " ".join(reversed(lines) if reverse else lines)))
    text = str(vr.summary(session, NOW))
    assert "22:00" in text and "80분" in text and "23:00" in text and "업체 확인 중" in text
    assert not session["cards"] and "입실 가능" not in text
    receive(mail(subject, "체크인 마감은 22:00입니다.", 2))
    assert "업체 확인 중" not in str(vr.summary(session, NOW))


@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("wording", ["변경할 수 있는지 문의 중입니다", "변경 여부를 확인 중입니다"])
def test_pickup_inquiry_never_becomes_update(session, receive, linked, wording):
    subject = "한라렌터카 회신" + (" (HL-0115)" if linked else "")
    receive(mail(subject, f"픽업을 14:30으로 {wording}."))
    assert not session["cards"]
    if linked:
        assert "업체 확인 중" in str(vr.summary(session, NOW))


@pytest.mark.parametrize("before,day,after,affected", [
    ("16T09:00", 15, "14:30", True),
    ("15T14:30", 16, "09:00", False),
])
def test_pickup_date_change_checks_proposed_day(session, receive, monkeypatch, before, day, after, affected):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(api, "_S", session)
    monkeypatch.setattr(api, "_trip", lambda s: {"chat": s["chat"]})
    state = session["state"]
    state.legs = []
    state.items[0].pickup_at = original = f"2027-01-{before}:00+09:00"
    receive(mail("한라렌터카 변경 안내", f"픽업을 1월 {day}일 {after}으로 변경했습니다."))
    old, = session["booking_suggestions"]
    assert state.items[0].pickup_at == original
    assert ("20:40" in session["cards"][old]["text"]) == affected
    state.notified[-1]["key"]["after"] = "2027-01-15T22:30:00+09:00"
    session["gmail"] = False
    client = TestClient(api.app)
    if affected:
        assert client.post("/chat/confirm", json={"card_id": old, "ok": True}).status_code == 409
        assert session["state"].items[0].pickup_at == original
    current, = session["booking_suggestions"]
    assert ("22:30" in session["cards"][current]["text"]) == affected
    assert client.post("/chat/confirm", json={"card_id": current, "ok": True}).status_code == 200
    assert f"01-{day}T{after}" in session["state"].items[0].pickup_at


def test_pickup_card_keeps_later_stop_preview_when_arrival_changes(session, receive):
    notice = session["state"].notified[-1]["key"]
    notice["after"] = "2027-01-15T13:10:00+09:00"
    receive(mail("한라렌터카 회신 (HL-0115)", "픽업을 19:30으로 변경했습니다."))
    old, = session["booking_suggestions"]
    for arrival in ("13:10", "20:40"):
        notice["after"] = f"2027-01-15T{arrival}:00+09:00"
        receive()
        current, = session["booking_suggestions"]
        text = session["cards"][current]["text"]
        assert f"RR901 도착 예정 01/15 {arrival}" in text
        assert "동문 식당" in text and "렌터카를 받기 전" in text
    assert old not in session["cards"]
    assert "11:40" in session["state"].items[0].pickup_at


def test_restore_uses_new_time_without_reactivating_cancelled_item(session):
    from reroute.pipeline.booking_sync import Suggestion

    rental = session["state"].items[0]
    rental.status = "cancelled"
    rental.pickup_at = "2027-01-16T09:00:00+09:00"
    restore = Suggestion("restore", "대체 예약", rental.id, value="2027-01-15T14:30:00+09:00")
    assert "20:40" in api._booking_flight_note(session, restore)
    assert rental.status == "cancelled" and "01-16T09:00" in rental.pickup_at


@pytest.mark.parametrize("refresh", [True, False])
def test_pending_pickup_checks_latest_arrival_before_apply(session, receive, monkeypatch, refresh):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(api, "_S", session)
    monkeypatch.setattr(api, "_trip", lambda s: {"chat": s["chat"]})
    client = TestClient(api.app)
    notice = session["state"].notified[-1]["key"]
    notice["after"] = "2027-01-15T13:10:00+09:00"
    receive(mail("한라렌터카 회신 (HL-0115)", "픽업을 14:30으로 변경했습니다."))
    old, = session["booking_suggestions"]
    notice["after"] = "2027-01-15T20:40:00+09:00"
    if refresh:
        receive()
    session["gmail"] = False  # 요청 시작 시 메일 조회를 생략해 승인 자체의 방어도 검사한다.
    denied = client.post("/chat/confirm", json={"card_id": old, "ok": True})
    assert denied.status_code == (404 if refresh else 409)
    assert "11:40" in session["state"].items[0].pickup_at
    current, = session["booking_suggestions"]
    assert current != old
    card, = [m["card"] for m in session["chat"] if m.get("card")]
    assert card["card_id"] == current and "20:40" in card["text"] and "14:30" in card["text"]
    api._booking_sync(session, [])
    assert list(session["booking_suggestions"]) == [current]
    assert client.post("/chat/confirm", json={"card_id": current, "ok": True}).status_code == 200
    assert "14:30" in session["state"].items[0].pickup_at


def test_pending_pickup_follows_correction_and_cancellation(session, receive):
    receive(mail("한라렌터카 회신 (HL-0115)", "픽업을 14:30으로 변경했습니다."))
    first, = session["booking_suggestions"]
    assert "20:40" in session["cards"][first]["text"]
    session["state"].notified[-1]["key"]["after"] = "2027-01-15T10:40:00+09:00"
    receive()
    corrected, = session["booking_suggestions"]
    assert corrected != first and "20:40" not in session["cards"][corrected]["text"]
    session["cancelled_arrivals"] = {"f"}
    receive()
    latest, = session["booking_suggestions"]
    assert latest != corrected and "결항" in session["cards"][latest]["text"]
    assert len(session["cards"]) == 1


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("refresh", [False, True])
def test_overnight_extension_rechecks_evening_flight(session, receive, monkeypatch, cancelled, refresh):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(api, "_S", session)
    monkeypatch.setattr(api, "_trip", lambda s: {"chat": s["chat"]})
    client = TestClient(api.app)
    state = session["state"]
    state.legs = []
    receive(mail("중문 숙소 회신 (JM-2201)", "체크인 마감을 22:00에서 00:30으로 연장했습니다."))
    old, = session["booking_suggestions"]
    initial = session["cards"][old]["text"]
    if cancelled:
        session["cancelled_arrivals"] = {"f"}
    else:
        state.notified[-1]["key"]["after"] = "2027-01-15T23:50:00+09:00"
    if refresh:
        receive()
    session["gmail"] = False
    result = client.post("/chat/confirm", json={"card_id": old, "ok": True})
    assert result.status_code == (404 if refresh else 409)
    assert "20:40" in initial and "01-15T22:00" in session["state"].items[2].checkin_until
    current, = session["booking_suggestions"]
    assert current != old and "01-16T00:30" in session["booking_suggestions"][current].value
    assert ("결항" if cancelled else "23:50") in session["cards"][current]["text"]


def test_polite_refusal_closes_previous_pickup(session, receive):
    subject = "한라렌터카 회신 (HL-0115)"
    receive(mail(subject, "픽업을 14:30으로 변경했습니다."))
    assert len(session["cards"]) == 1
    receive(mail(subject, "14:30으로 변경해 드릴 수 없습니다.", 2))
    assert not session["cards"] and "14:30 요청 불가" in str(vr.summary(session, NOW))


@pytest.mark.parametrize("change", [
    "1월 15일 체크인 마감을 22:00에서 00:30으로 연장했습니다.",
    "체크인 마감을 22:00에서 1월 16일 00:30으로 연장했습니다.",
    "체크인 마감을 00:30으로 연장했습니다.",
])
@pytest.mark.parametrize("withdraw", [False, True])
def test_overnight_deadline_approval(session, receive, monkeypatch, change, withdraw):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(api, "_S", session)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    session.update(onboarded=True, scenario_id="custom", mode="cached", events={}, seq=0)
    state = session["state"]
    state.legs = []
    state.notified[0].update(event_id="test", revision=1)
    state.items.append(Item(id="back", type="flight", flight="RR902", arrive="2027-01-16T19:00:00+09:00"))
    client = TestClient(api.app)
    subject = "중문 숙소 회신 (JM-2201)"
    receive(mail(subject, change))
    cid, = session["booking_suggestions"]
    old, card = session["booking_suggestions"][cid], session["cards"][cid]
    assert "01-16T00:30" in old.value and "230분" in str(vr.summary(session, NOW))
    body = {"card_id": cid, "ok": True}
    if withdraw:
        receive(mail(subject, "00:30까지 연장은 불가합니다.", 2))
        assert not session["cards"] and not session["booking_suggestions"]
        session["gmail"] = False
        assert client.post("/chat/confirm", json=body).status_code == 404
        session["booking_suggestions"][cid], session["cards"][cid] = old, card
        assert client.post("/chat/confirm", json=body).status_code == 409
        assert "01-15T22:00" in state.items[2].checkin_until
        return
    session["gmail"] = False
    assert client.post("/chat/confirm", json=body).status_code == 200
    assert "01-16T00:30" in session["state"].items[2].checkin_until
    assert "230분" in str(vr.summary(session, NOW))
    session["state"].notified[0]["key"]["after"] = "2027-01-15T22:30:00+09:00"
    assert "120분" in str(vr.summary(session, NOW))
    session["gmail"] = True
    receive(mail(subject, "체크인 마감을 00:30에서 01:00으로 연장했습니다.", 3))
    assert "150분" in str(vr.summary(session, NOW))


@pytest.mark.parametrize("change", [
    "체크인 마감을 22:00에서 00:30으로 연장했습니다.",
    "1월 15일 체크인 마감을 22:00에서 00:30으로 연장했습니다.",
    "체크인 마감을 1월 16일 00:30으로 연장했습니다.",
    "체크인 마감을 00:30으로 연장했습니다.",
])
def test_approved_extension_replayed_after_restart(db, personal_inbox, session, monkeypatch, change):
    rows, _ = db
    c = memory.start()
    memory.gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    cards = c.get("/bookings", params=dates).json()["cards"]
    created = c.post("/trip", json={"selected": {card["id"]: {} for card in cards}, **dates}).json()
    uid = c.headers["X-Trip-Id"] = created["instance_id"]
    archive = rows[uid]["itinerary"]
    archive["items"].extend([
        session["state"].items[2].model_dump(mode="json"),
        {"id": "back", "type": "flight", "flight": "RR902", "arrive": "2027-01-16T19:00:00+09:00"},
    ])
    archive["vendor_links"] = {"h": session["vendor_links"]["h"].model_dump(mode="json")}
    subject = "중문 숙소 회신 (JM-2201)"
    inbox = [mail("항공편 변경", "2027년 1월 15일 RR901편 도착 시각 10:40에서 20:40으로 변경"),
             mail(subject, change, 2)]
    monkeypatch.setattr(personal_gmail, "inbox", lambda *a, **kw: list(inbox))
    monkeypatch.setattr(api, "_now", lambda s: NOW)

    def reopen():
        trip_memory._active.clear()
        memory.trip(c)  # 저장된 여행 복원
        view = memory.trip(c)  # 첫 Gmail 조회
        active = next(iter(trip_memory._active.values()))
        return view, active

    view, active = reopen()
    cid, = active["booking_suggestions"]
    assert "230분" in str(view.get("vendor_replies"))
    body = {"card_id": cid, "ok": True}
    assert "approved_cutoff_received" not in rows[uid]["itinerary"]["vendor_links"]["h"]
    assert c.post("/chat/confirm", json=body).status_code == 200
    assert rows[uid]["itinerary"]["vendor_links"]["h"]["approved_cutoff_received"]
    for _ in range(2):
        view, active = reopen()
        assert not active["booking_suggestions"]
        assert "230분" in str(view.get("vendor_replies"))
        assert "330분" not in str(view["vendor_replies"])
        assert c.post("/chat/confirm", json=body).status_code == 404
        hotel = next(i for i in view["items"] if i["id"] == "h")
        assert "01-16T00:30" in hotel["checkin_until"]
        assert len([r for r in view["schedule_log"] if r["item_id"] == "h"]) == 1
    assert change not in str(rows[uid]) and "JM-2201" not in str(rows[uid])

    # 이후 새 확정은 막지 않는다. 다시 열어 두 확정을 오래된 순서로 읽어도 되돌리지 않는다.
    inbox.append(mail(subject, "체크인 마감을 00:30에서 01:00으로 연장했습니다.", 3))
    view, active = reopen()
    second, = active["booking_suggestions"]
    assert "01-16T01:00" in active["booking_suggestions"][second].value
    assert c.post("/chat/confirm", json={"card_id": second, "ok": True}).status_code == 200
    view, active = reopen()
    assert not active["booking_suggestions"]
    assert "260분" in str(view.get("vendor_replies"))
    inbox.reverse()
    inbox.append(mail("항공편 변경", "2027년 1월 15일 RR901편 도착 시각 20:40에서 22:30으로 변경", 4))
    view, active = reopen()
    assert not active["booking_suggestions"]
    assert "150분" in str(view.get("vendor_replies"))


def test_legacy_hotel_history_uses_only_matching_contiguous_changes(session):
    state = session["state"]
    base = datetime.fromisoformat("2027-12-31T22:00:00+09:00")
    approved = base + timedelta(minutes=150)
    latest = approved + timedelta(minutes=30)
    state.schedule_log = [
        {"item_id": "h", "before": base.isoformat(), "after": approved.isoformat()},
        {"item_id": "other", "before": None, "after": latest.isoformat()},
        {"item_id": "h", "before": approved.isoformat(), "after": latest.isoformat()},
    ]
    assert vr._hotel_base(state, "h", latest) == base
    moved = latest + timedelta(days=1)
    assert vr._hotel_base(state, "h", moved) == moved
    state.schedule_log.append({"item_id": "h", "before": latest.isoformat(), "after": moved.isoformat()})
    assert vr._hotel_base(state, "h", moved) == moved
    state.schedule_log.append({"item_id": "h", "before": None, "after": latest.isoformat()})
    assert vr._hotel_base(state, "h", latest) == latest


def q(value, quote):
    return {"value": value, "quote": quote}


@pytest.fixture
def ai(session, receive, monkeypatch):
    """규칙이 못 읽은 메일을 모델 각본으로 읽고 여행에 넣는다. seen에는 모델이 본 글이 남는다."""
    seen = []
    monkeypatch.setattr(api, "_gmail_mode", lambda key: "replay")
    monkeypatch.setattr(api, "_NOTICES", {})
    monkeypatch.setattr(api, "_NOTICE_FAILS", {})
    monkeypatch.setitem(api._USED, "calls", 0)

    def run(row, *replies, **trip):
        left = list(replies)

        def invoke(messages):
            seen.append(messages[-1].content)
            return left.pop(0)

        model = SimpleNamespace(with_structured_output=lambda *a, **k: SimpleNamespace(invoke=invoke))
        monkeypatch.setattr(api.agent, "make_model", lambda *a, **k: model)
        receive(*api._read_notices([row], {k: session[k] for k in ("state", "vendor_links")} | trip))
        return list(session["booking_suggestions"].values())

    run.seen = seen
    return run


LATE = "차량은 오후 2시 30분에 준비해 두는 것으로 처리해 드렸어요."
MOVED = {"kind": "time_change", "item": 1, "time": q("오후 2시 30분", LATE)}


def test_ai_reads_free_form_vendor_change_as_card(session, ai):
    before = session["state"].model_dump()
    card, = ai(mail("한라렌터카 안내", LATE + "\n연락처 010-1234-5678\n예약번호 ZX-99887"), MOVED)
    assert (card.item_id, card.action, card.value[11:16]) == ("r", "update", "14:30")
    assert session["state"].model_dump() == before and "등록되지 않은" not in card.text
    assert "010-1234" not in ai.seen[0] and "ZX-99887" not in ai.seen[0]


@pytest.mark.parametrize("known", [True, False])
def test_unregistered_vendor_card_warns_and_never_replaces_registered_one(session, ai, receive, known):
    if known:
        receive(mail("한라렌터카 회신 (HL-0115)", "픽업을 13:00으로 변경했습니다."))
    row = mail("한라렌터카 안내", LATE, 2).model_copy(update={"verified": False})
    card, = ai(row, MOVED)
    assert card.value[11:16] == ("13:00" if known else "14:30")
    assert ("등록되지 않은 발신자" in card.text) is not known


@pytest.mark.parametrize("reading", [
    MOVED | {"time": q("오후 3시", "오후 3시로 바꿨어요")},  # 지어낸 인용
    MOVED | {"time": q("2시", LATE)},  # 오전·오후를 모름
    MOVED | {"time": q("2시 30분", LATE)},
    MOVED | {"date": q("다음 날", "다음 날")},
    MOVED | {"time": None},
])
def test_ai_unclear_value_asks_to_read_the_mail(session, ai, reading):
    assert not ai(mail("한라렌터카 안내", LATE), reading)
    assert "직접 확인" in session["chat"][-1]["text"]


def test_ai_late_night_check_in_moves_to_next_day(session, ai):
    line = "체크인은 새벽 1시까지 받아 드리기로 변경해 두었습니다."
    card, = ai(mail("늦은 입실", line), {"kind": "time_change", "item": 2, "time": q("새벽 1시까지", line)})
    assert card.value.startswith("2027-01-16T01:00")


@pytest.mark.parametrize("row,trip", [
    (mail("한라렌터카 회신 (HL-0115)", "픽업을 14:30으로 변경했습니다."), {}),  # 규칙이 읽는다
    (mail("본인 확인", "인증번호 482913을 입력해 변경을 완료하세요."), {}),
    (mail("한라렌터카 안내", LATE), {"since": NOW + timedelta(days=1)}),  # 여행을 만들기 전 메일
])
def test_ai_is_not_called(session, ai, row, trip):
    ai(row, **trip)
    assert not ai.seen


def test_ai_booking_reads_stop_at_half_of_daily_cap(session, ai, monkeypatch):
    monkeypatch.setitem(api._USED, "calls", 0)
    api._used_today()
    monkeypatch.setitem(api._USED, "calls", api.DAILY_LLM_CALLS // 2)
    ai(mail("한라렌터카 안내", LATE))
    assert not ai.seen


@pytest.mark.parametrize("before,event", [("10:40", True), ("11:40", False)])
def test_airline_mail_without_flight_number(session, ai, monkeypatch, before, event):
    """바뀌기 전 도착 시각이 내 예약과 같을 때만 내 항공편으로 본다."""
    line = f"항공편 제주 도착 예정 {before} → 12:40"
    session["state"].notified = []
    got = []
    monkeypatch.setattr(api, "_process", lambda s, e, **k: got.append(e))
    ai(mail("항공편 스케줄 안내", line), {"kind": "time_change", "before": q(before, line), "after": q("12:40", line)},
       {"kind": "other"})
    assert [(e.flight, e.after.strftime("%H:%M")) for e in got] == ([("RR901", "12:40")] if event else [])
