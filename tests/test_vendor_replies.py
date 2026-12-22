"""개인 Gmail 여행에 선택한 예약의 회신만 표시한다. 메일과 DB는 모두 모의 응답."""

import base64
from datetime import datetime, timedelta
from email.message import EmailMessage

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
    msg["Authentication-Results"] = "mx.google.com; dkim=pass"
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
