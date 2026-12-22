"""로그인 사용자 메일함의 예약 메일 읽기(모델 없이 규칙만). 실제로 보낸 시험 메일 4통 그대로."""
from datetime import UTC, date, datetime

import pytest

from reroute import personal_gmail
from reroute.agent import booking_extract as bx
from reroute.pipeline import gmail
from reroute.tools.loader import load_trip_state

MAILS = {
    "[e-티켓] 리루트항공 예약이 확정되었습니다 (RR901)": "예약이 확정되었습니다.\n편명: RR901 김포(GMP) → 제주(CJU)\n"
        "출발: 2027년 1월 15일 09:30\n도착: 2027년 1월 15일 10:40\n예약번호: RR-0115\n탑승객: 홍길동\n본 메일은 발신 전용입니다.",
    "렌터카 예약 확정 안내 (HL-0115)": "고객님의 렌터카 예약이 확정되었습니다.\n업체: 한라렌터카 노형점\n"
        "지점 주소: 제주특별자치도 제주시 노연로 12\n픽업: 2027년 1월 15일 11:40\n"
        "영업시간: 08:00~21:00 (마감 이후 픽업 불가)\n예약번호: HL-0115",
    "예약 완료: 중문 바다정원 스테이 1/15 1박": "중문 바다정원 스테이 예약이 완료되었습니다.\n"
        "주소: 제주특별자치도 서귀포시 중문관광로72번길 35\n"
        "체크인: 2027년 1월 15일 15:00~22:00 (22:00 이후 체크인 불가)\n예약번호: JM-2201",
    "식당 예약 확정 안내 1월 15일 19:00": "식당 예약이 확정되었습니다.\n식당: 동문 흑돼지집\n"
        "주소: 제주특별자치도 제주시 관덕로14길 20\n일시: 2027년 1월 15일 19:00\n인원: 2명\n예약번호: DM-1915",
}


def _mail(subject, text):
    return gmail.Mail(record_id="mail-" + str(abs(hash(subject))), sender="미확인 발신자", verified=False, signed=True,
                      subject=subject, text=text, received_at=datetime(2026, 12, 21, 5, 47, tzinfo=UTC))


@pytest.mark.parametrize(("subject", "kind", "title", "at", "deadline", "location"), [
    ("[e-티켓] 리루트항공 예약이 확정되었습니다 (RR901)", "flight", "RR901", "10:40", None, "제주(CJU)"),
    ("렌터카 예약 확정 안내 (HL-0115)", "rental", "한라렌터카 노형점", "11:40", "21:00", "제주특별자치도 제주시 노연로 12"),
    ("예약 완료: 중문 바다정원 스테이 1/15 1박", "hotel", "중문 바다정원 스테이", "15:00", "22:00",
     "제주특별자치도 서귀포시 중문관광로72번길 35"),
    ("식당 예약 확정 안내 1월 15일 19:00", "event", "동문 흑돼지집", "19:00", None, "제주특별자치도 제주시 관덕로14길 20"),
])
def test_sent_test_mails_all_become_cards(subject, kind, title, at, deadline, location):
    mail = _mail(subject, MAILS[subject])
    reading = personal_gmail.read_booking(mail)
    assert reading is not None and reading.kind == kind
    card = bx.classify(mail, reading, load_trip_state(), (date(2027, 1, 15), date(2027, 1, 16)))
    assert card.status == "sure" and not card.dropped  # 인용이 모두 원문과 맞음
    assert card.title == title and card.at.startswith("2027-01-15T" + at)
    assert (card.deadline[11:16] if card.deadline else None) == deadline
    assert card.values["location"].value == location


def test_not_a_booking():
    assert personal_gmail.read_booking(_mail("Re: 렌터카 예약 확정 안내", MAILS["렌터카 예약 확정 안내 (HL-0115)"])) is None
    assert personal_gmail.read_booking(_mail("항공편 변경 안내", "RR901편 예약이 확정되었습니다.")) is None


@pytest.mark.parametrize(("subject", "text"), [
    ("RR901 추가 지연 안내 · 재발송", "자세한 내용은 앱에서 확인하세요."),
    ("RR901 flight delay update", "Please check the app."),
    ("RR901 운항 안내", "2027년 1월 15일 RR901편 제주 도착 예정 시각이 10:50에서 13:10으로 변경되었습니다."),
    ("RR901 flight information", "Flight RR901 arrival in Jeju on January 15, 2027 has changed from 10:50 to 13:10."),
    ("RR901 운항 안내", "2027년 1월 15일 RR901편이 결항되었습니다."),
])
def test_flight_notice_is_not_a_new_booking(subject, text):
    """지연·결항 공지는 모델에 묻지 않고 예약에서 뺀다. 제목이 평범하면 본문으로 알아본다."""
    assert personal_gmail.reading(_mail(subject, text), lambda m: pytest.fail("공지를 예약으로 읽음")) is None


def _v(text):
    return bx.Value(value=text, quote=text)


def test_ai_reads_mail_the_rules_miss_and_quotes_are_still_checked():
    text = "Your trip is ready\nFlight KE1207 to Jeju (CJU)\nArrives Jan 15, 2027 10:40"
    mail = _mail("Your itinerary", text)
    calls = []

    def ai(m):
        calls.append(m.record_id)
        return bx.Reading(kind="flight", flight=_v("KE1207"), title=_v("KE1207"), date=_v("Jan 15, 2027"),
                          time=_v("10:40"), location=_v("Jeju (CJU)"),
                          reservation_id=bx.Value(value="ZZ999", quote="지어낸 줄"))
    assert personal_gmail.read_booking(mail) is None  # 규칙은 못 읽는 메일
    got = personal_gmail.reading(mail, ai)
    card = bx.classify(mail, got, load_trip_state(), (date(2027, 1, 15), date(2027, 1, 16)))
    assert card.kind == "flight" and card.status == "sure" and card.at.startswith("2027-01-15T10:40")
    assert "reservation_id" in card.dropped  # 원문에 없는 인용은 버린다
    personal_gmail.reading(mail, ai)
    assert calls == [mail.record_id]  # 같은 메일은 AI를 다시 부르지 않는다


def test_ai_not_a_booking_and_failure_falls_back_to_rules():
    ad = _mail("이번 주 특가 예약하세요", "지금 예약하면 30% 할인")
    assert personal_gmail.reading(ad, lambda m: bx.Reading(kind="other")) is None

    def broken(m):
        raise RuntimeError("model down")
    hotel = _mail("예약 완료: 중문 바다정원 스테이 1/15 1박", MAILS["예약 완료: 중문 바다정원 스테이 1/15 1박"])
    assert personal_gmail.reading(hotel, broken).kind == "hotel"  # 규칙으로 대신
    assert personal_gmail.reading(_mail("예약 취소 안내", "예약이 취소되었습니다"), broken) is None


def test_booking_ai_only_with_real_model_and_within_daily_cap(monkeypatch):
    from reroute import api
    monkeypatch.setattr(api, "_gmail_mode", lambda _: "cached")
    assert api._booking_ai() is None  # 녹화 재생 모드면 규칙만

    class Reader:
        def invoke(self, messages):
            return bx.Reading(kind="event", title=_v("동문 흑돼지집"))
    monkeypatch.setattr(api, "_gmail_mode", lambda _: "replay")
    monkeypatch.setattr(api.agent, "make_model", lambda mode: object())
    monkeypatch.setattr(api.booking_extract, "structured", lambda model: Reader())
    monkeypatch.setattr(api, "_used_today", lambda: 0)
    monkeypatch.setitem(api._USED, "calls", 0)
    read = api._booking_ai()
    assert read(_mail("식당", "식당: 동문 흑돼지집")).kind == "event" and api._USED["calls"] == 1
    monkeypatch.setattr(api, "_used_today", lambda: api.DAILY_LLM_CALLS)
    assert read(_mail("식당", "식당: 동문 흑돼지집")) is None  # 상한이면 부르지 않음 → 규칙
