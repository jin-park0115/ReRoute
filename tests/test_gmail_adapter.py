"""메일 받기 어댑터 (#112): 예제 메일 → Event → 기존 관문. AI·지메일은 부르지 않는다."""

import json
import re
from datetime import datetime
from email.message import EmailMessage

import pytest

from reroute.gates.prefilter import gate_in
from reroute.pipeline import gmail
from reroute.tools.loader import (
    load_all_scenarios,
    load_scenario_inputs,
    load_trip_state,
)

SENDERS = gmail.load_senders()


def mail(name):
    return gmail.parse_mail((gmail.EMAILS / name).read_bytes(), SENDERS)


def event(name):
    return gmail.to_event(mail(name), load_trip_state())


def test_sample_mails_are_fake():
    files = sorted(gmail.EMAILS.glob("*.eml"))
    assert len(files) >= 10
    for path in files:
        domains = re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)*)", path.read_bytes().decode("ascii", "ignore"))
        assert domains and all(d.endswith(".example") for d in domains), path.name


def test_airline_delay_mail_becomes_s1_event():
    e, reason = event("06-ke1207-delay.eml")
    s1 = load_scenario_inputs("S1")[1][0]
    keys = ("type", "flight", "before", "after", "body", "sender_verified", "occurred_at", "trip_id", "tz")
    assert reason == "항공편 시각 변경"
    assert {k: getattr(e, k) for k in keys} == {k: getattr(s1, k) for k in keys}
    assert gate_in(e, load_trip_state())["pass"]


def test_english_mail_with_ads_and_table():
    e, _ = event("07-ke1207-delay-en.eml")
    assert (e.flight, e.after.isoformat()) == ("KE1207", "2027-05-24T20:30:00+09:00")
    assert e.body == "Flight KE1207 arrival time has changed from 18:00 to 20:30 on May 24."


@pytest.mark.parametrize(("line", "received", "want"), [
    ("5월 24일 KE1207편", "2027-05-24T14:05:00+09:00", "2027-05-24"),
    ("5월 24일 KE1207편", "2026-12-15T10:00:00+09:00", "2027-05-24"),  # 시연 계정으로 지금 받아도 다가올 날짜
    ("2027년 5월 24일", "2026-12-15T10:00:00+09:00", "2027-05-24"),
    ("May 24, 2027", "2026-12-15T10:00:00+09:00", "2027-05-24"),
    ("5월 20일", "2027-05-24T14:05:00+09:00", "2027-05-20"),  # 며칠 전 일은 올해
    ("no date", "2027-05-24T14:05:00+09:00", None),
])
def test_date_without_year_is_upcoming(line, received, want):
    found = gmail._date(line, datetime.fromisoformat(received))
    assert (found.isoformat() if found else None) == want


def test_same_mail_twice_is_one_event():
    m = mail("06-ke1207-delay.eml")
    events, skipped = gmail.events_from([m, m], load_trip_state())
    assert len(events) == 1 and skipped == [(m.record_id, "같은 메일 다시 읽음")]
    state = load_trip_state()
    assert gate_in(events[0], state)["pass"]
    assert gate_in(events[0], state)["decision"] == "silent_duplicate"  # 다음 실행에서 다시 읽어도 #17이 막음


@pytest.mark.parametrize(("name", "verified", "sender"), [
    ("06-ke1207-delay.eml", True, "대한항공"),
    ("08-fake-delay.eml", False, "미확인 발신자"),  # 등록 주소지만 DKIM 실패(사칭)
    ("11-forwarded-delay.eml", False, "미확인 발신자"),  # 친구가 전달
])
def test_sender_verified_only_when_registered_and_signed(name, verified, sender):
    m = mail(name)
    assert (m.verified, m.sender) == (verified, sender)


@pytest.mark.parametrize(("name", "reason"), [
    ("01-ke1207-ticket.eml", "예약 메일(#113 예약 카드에서 읽음)"),
    ("03-haesol-stay.eml", "예약 메일(#113 예약 카드에서 읽음)"),
    ("05-exhibition.eml", "예약 메일(#113 예약 카드에서 읽음)"),
    ("10-newsletter.eml", "여행 소식 아님"),
])
def test_bookings_and_unrelated_are_not_events(name, reason):
    assert event(name) == (None, reason)


def test_vendor_reply_keeps_only_reply_text():
    e, _ = event("12-barun-reply.eml")
    assert (e.type, e.item, e.sender_verified) == ("vendor_reply", "CAR-1", True)
    assert e.body == load_scenario_inputs("S1")[1][2].body  # 서명·인용 제외


def test_one_demo_sender_two_roles():
    senders = {"demo@airline.example": {"label": "시연", "subject_items": {"렌터카 회신": "CAR-1"}}}
    m = EmailMessage()
    m["From"] = "demo@airline.example"
    m["Date"] = "Mon, 24 May 2027 15:30:00 +0900"
    m["Authentication-Results"] = "mx.example; dkim=pass header.d=airline.example"
    m["Subject"] = "항공편 연착"
    m.set_content("KE1207편 제주 도착 예정 시각이 18:00에서 20:30으로 변경되었습니다.")
    notice = gmail.parse_mail(bytes(m), senders)
    assert notice.item is None and gmail.to_event(notice, load_trip_state())[0].type == "flight_arrival_changed"
    m.replace_header("Subject", "렌터카 회신")
    m.set_content("5월 25일 09:00 픽업 가능합니다.")
    reply = gmail.parse_mail(bytes(m), senders)
    assert reply.item == "CAR-1" and gmail.to_event(reply, load_trip_state())[0].type == "vendor_reply"
    del m["Authentication-Results"]
    assert gmail.parse_mail(bytes(m), senders).item is None


@pytest.mark.parametrize(("results", "ok"), [
    ("dkim=pass header.i=@other.example; dmarc=pass (p=REJECT) header.from=airline.example", True),
    ("dkim=pass header.i=@airline.example; dmarc=fail header.from=airline.example", False),  # DMARC가 있으면 DKIM으로 대신하지 않는다
    ("dkim=pass header.i=@airline.example; dmarc=temperror", False),
    ("dkim=pass header.i=@airline.example header.s=s1", True),  # Gmail 형식, DMARC 결과 없음
    ("dkim=pass header.d=AIRLINE.example; dmarc=none", True),
    ("dkim=pass header.i=@evil.example; dkim=pass header.i=@airline.example", True),
    ("dkim=pass header.i=@evil.example", False),  # 사칭범이 자기 도메인으로 한 서명
    ("dkim=pass header.d=evil.example header.i=@airline.example", False),
    ("dkim=pass header.i=@airline.example.evil.example", False),
    ("dkim=pass", False),
    ("dkim=fail header.i=@airline.example", False),
    ("spf=pass smtp.mailfrom=airline.example", False),
    ("spf=pass (domain of dmarc=pass@evil.example) smtp.mailfrom=dmarc=pass@evil.example", False),  # 봉투 주소에 숨긴 글자
    ('spf=pass (domain of "); dmarc=pass ("@evil.example) smtp.mailfrom="; dmarc=pass "@evil.example', False),
])
def test_sender_needs_dmarc_or_same_domain_signature(results, ok):
    m = EmailMessage()
    m["Authentication-Results"] = "mx.google.com; " + results
    m["Authentication-Results"] = "mx.evil.example; dmarc=pass"  # 받은 서버의 결과(맨 위)만 본다
    m["From"], m["Date"], m["Subject"] = "대한항공 <noreply@airline.example>", "Mon, 24 May 2027 14:05:00 +0900", "x"
    m.set_content("x")
    got = gmail.parse_mail(bytes(m), SENDERS)
    assert (got.signed, got.verified, got.sender) == (ok, ok, "대한항공" if ok else "미확인 발신자")


def test_html_only_mail():
    m = EmailMessage()
    m["From"], m["Subject"], m["Date"], m["Message-ID"] = "a@b.example", "x", "Mon, 24 May 2027 14:05:00 +0900", "<h@b.example>"
    m.set_content("<p>KE1207편 도착 시각이 18:00에서 20:30으로 변경되었습니다.</p>", subtype="html")
    e, _ = gmail.to_event(gmail.parse_mail(bytes(m), SENDERS), load_trip_state())
    assert e.body == "KE1207편 도착 시각이 18:00에서 20:30으로 변경되었습니다."


def test_events_keep_no_address_or_full_text():
    events, _ = gmail.events_from(gmail.read_folder(), load_trip_state())
    for e in events:
        dumped = json.dumps(e.model_dump(mode="json"), ensure_ascii=False)
        assert "@" not in dumped and "http" not in dumped
        assert len(e.body) <= gmail.BODY_MAX


def _gmail_scenarios():
    return [s for kind in ("dev", "eval") for s in load_all_scenarios(kind) if "emails" in s]


@pytest.mark.parametrize("scenario", _gmail_scenarios(), ids=lambda s: s["scenario_id"])
def test_track_scenarios_come_from_mails(scenario):
    events, _ = gmail.events_from([mail(n) for n in scenario["emails"]], load_trip_state())
    assert [e.model_dump(mode="json", exclude_none=True) for e in events] == scenario["events"]
    # 관문이 정하는 판단은 AI 없이 정답과 같다(에이전트로 넘어가는 것만 빼고)
    state, inputs = load_scenario_inputs(scenario["scenario_id"])
    for e in inputs:
        gate = gate_in(e, state)
        want = scenario["expected"]["decision_per_event"][e.event_id]
        assert gate["pass"] if want == "intervene" else gate["decision"] == want


def test_gmail_mode_needs_credentials(tmp_path, monkeypatch):
    pytest.importorskip("googleapiclient")
    monkeypatch.setattr(gmail, "TOKEN", tmp_path / "token.json")
    monkeypatch.delenv("GMAIL_CREDENTIALS_FILE", raising=False)
    with pytest.raises(SystemExit, match="GMAIL_CREDENTIALS_FILE"):
        gmail.read_gmail()


def test_local_senders_file_adds_demo_address(tmp_path, monkeypatch):
    local = tmp_path / "senders.json"
    local.write_text(json.dumps({"senders": {"Demo@Mail.Example": {"label": "시연 항공사"}}}), encoding="utf-8")
    monkeypatch.setenv("GMAIL_SENDERS_FILE", str(local))
    assert gmail.load_senders()["demo@mail.example"] == {"label": "시연 항공사"}


def test_relative_senders_path_is_from_repo_root(tmp_path, monkeypatch):
    local = tmp_path / "senders.json"
    local.write_text(json.dumps({"senders": {"a@b.example": {"label": "x"}}}), encoding="utf-8")
    monkeypatch.setattr(gmail, "ROOT", tmp_path)
    monkeypatch.chdir(tmp_path.parent)  # 저장소 밖에서 실행해도
    monkeypatch.setenv("GMAIL_SENDERS_FILE", "senders.json")
    assert "a@b.example" in gmail.load_senders()


def _notice(text, received, verified=True):
    """시연 계정의 항공사 공지(확인된 발신자). 받은 시각은 한국 시간."""
    return gmail.Mail(record_id="mail-notice", sender="대한항공" if verified else "미확인 발신자", verified=verified,
                      subject="[운항 정보] 안내", text=text, received_at=datetime.fromisoformat(received + "+09:00"))


@pytest.mark.parametrize(("text", "received"), [
    ("KE1207편 제주 도착 예정 시각이 18:00에서 20:30으로 변경되었습니다.", "2027-05-23T22:00"),  # 전날 밤, 날짜 없음
    ("KE1207편 도착 시각 변경 안내\n변경 전 18:00\n변경 후 20:30", "2027-05-24T08:00"),  # 줄이 나뉜 표
    ("5월 24일 KE1207편 제주 도착이 오후 6:00에서 오후 8:30으로 변경되었습니다.", "2027-05-24T08:00"),
    ("Flight KE1207 arrival changed from 6:00 PM to 8:30 PM on May 24.", "2027-05-24T08:00"),
])
def test_notice_formats_reach_the_agent(text, received):
    state = load_trip_state()
    e, _ = gmail.to_event(_notice(text, received), state)
    assert (e.type, e.before.isoformat(), e.after.isoformat()) == (
        "flight_arrival_changed", "2027-05-24T18:00:00+09:00", "2027-05-24T20:30:00+09:00")
    assert gate_in(e, state)["pass"]


def test_dateless_notice_uses_registered_date_only_when_original_time_matches():
    """원래 시각이 등록 도착 시각(18:00)과 다르면 출발 변경일 수 있어 등록 날짜를 쓰지 않는다."""
    e, _ = gmail.to_event(_notice("KE1207편 시각이 16:55에서 19:25로 변경되었습니다.", "2027-05-23T22:00"), load_trip_state())
    assert e.before.date().isoformat() == "2027-05-23"
    # 운항일이 지난 뒤 받은 날짜 없는 공지는 다른 날 같은 편명일 수 있어 등록 날짜로 맞추지 않는다
    e, _ = gmail.to_event(_notice("KE1207편 도착 시각이 18:00에서 20:30으로 변경되었습니다.", "2027-05-25T09:00"), load_trip_state())
    assert e.before.date().isoformat() == "2027-05-25"


@pytest.mark.parametrize(("verified", "reason"), [(True, "항공편 결항 · 직접 확인 필요"), (False, "미확인 발신자의 항공편 통지")])
def test_cancellation_is_held_not_dropped(verified, reason):
    state = load_trip_state()
    e, _ = gmail.to_event(_notice("KE1207편이 기상 악화로 결항되었습니다.", "2027-05-24T08:00", verified), state)
    assert (e.type, e.flight) == ("flight_cancelled", "KE1207")
    assert gate_in(e, state) == {"pass": False, "decision": "hold", "reason": reason}


# 희주 님 #142 리뷰의 경계 예문
@pytest.mark.parametrize("text", [
    "KE1207편 운항 시각 변경\n변경 전 출발 16:55 도착 18:00\n변경 후 출발 19:25 도착 20:30",  # 표: 도착 시각을 읽는다
    "KE1207편 도착 시각이 18:00에서 20:30으로 변경되었습니다.\n본 메일은 2027년 5월 20일 기준 정보입니다.",  # 꼬리 날짜
    "예약번호 1234567\nKE1207편\n변경 전 18:00\n변경 후 20:30",  # 숫자 예약번호는 편명이 아니다
])
def test_review_edge_notices_still_read(text):
    state = load_trip_state()
    e, _ = gmail.to_event(_notice(text, "2027-05-23T22:00"), state)
    assert (e.type, e.flight, e.before.isoformat(), e.after.isoformat()) == (
        "flight_arrival_changed", "KE1207", "2027-05-24T18:00:00+09:00", "2027-05-24T20:30:00+09:00")
    assert gate_in(e, state)["pass"]


def test_departure_change_is_held_not_read_as_arrival():
    state = load_trip_state()
    e, _ = gmail.to_event(_notice("5월 24일 KE1207편 출발 시각이 16:55에서 19:25로 변경되었습니다.", "2027-05-24T08:00"), state)
    assert e.type == "flight_change_unclear"
    assert gate_in(e, state) == {"pass": False, "decision": "hold", "reason": "출발 변경일 수 있음 · 직접 확인 필요"}


def test_follow_up_notice_from_previous_change_is_read():
    """연속 공지: 앞서 받은 20:30에서 21:10으로 다시 바뀌면 받는다."""
    state = load_trip_state()
    first, _ = gmail.to_event(_notice("KE1207편 도착 시각이 18:00에서 20:30으로 변경되었습니다.", "2027-05-24T08:00"), state)
    assert gate_in(first, state)["pass"]
    m = _notice("KE1207편 도착 시각이 20:30에서 21:10으로 변경되었습니다.", "2027-05-24T09:00")
    second, _ = gmail.to_event(m.model_copy(update={"record_id": "mail-notice-2"}), state)
    assert (second.type, second.after.isoformat()) == ("flight_arrival_changed", "2027-05-24T21:10:00+09:00")


@pytest.mark.parametrize("text", [
    "[예약 확정] KE1207편 결항 시 환불 규정은 홈페이지를 참고하세요.",
    "KE1207편은 결항 없이 정상 운항합니다.",
])
def test_not_cancellations(text):
    e, _ = gmail.to_event(_notice(text, "2027-05-24T08:00"), load_trip_state())
    assert e is None
