"""모델로 항공사 메일 읽기 (#157): 각본 모델(유료 호출 없음)로 읽기 → 코드가 인용 대조 → 규칙과 같은 이벤트."""

from datetime import datetime

import pytest
from conftest import ScriptedModel
from langchain_core.messages import AIMessage

from reroute.agent import mail_read
from reroute.agent.cache import CacheMiss
from reroute.gates.prefilter import gate_in
from reroute.pipeline import gmail
from reroute.tools.loader import load_trip_state

ARROW = "대한항공 운항 안내\n고객님 안녕하세요.\n예약번호: ZX9Q1A\n운항편: KE1207 (5월 24일)\n제주 도착 예정 18:00 → 20:30"


def v(value, quote):
    return {"value": value, "quote": quote}


def notice(text, verified=True, received="2027-05-24T08:00"):
    return gmail.Mail(record_id="mail-model", sender="대한항공" if verified else "미확인 발신자", verified=verified,
                      subject="[운항 정보] 안내", text=text, received_at=datetime.fromisoformat(received + "+09:00"))


def reader(*readings):
    """각본대로 답하는 모델. 답이 모자라면(=부르면 안 되는 곳에서 부르면) 테스트가 실패한다."""
    model = ScriptedModel(messages=iter(
        AIMessage(content="", tool_calls=[{"name": "Notice", "args": r, "id": str(i)}]) for i, r in enumerate(readings)))
    return mail_read.Reader(model)


TIME_CHANGE = {"kind": "time_change", "flight": v("KE1207", "운항편: KE1207 (5월 24일)"),
               "date": v("5월 24일", "운항편: KE1207 (5월 24일)"),
               "before": v("18:00", "제주 도착 예정 18:00 → 20:30"), "after": v("20:30", "제주 도착 예정 18:00 → 20:30")}


def test_rules_miss_arrow_format_and_model_reads_it():
    state = load_trip_state()
    assert gmail.to_event(notice(ARROW), state) == (None, "여행 소식 아님")  # 규칙만으로는 못 읽는다
    e, _ = gmail.to_event(notice(ARROW), state, read=reader(TIME_CHANGE))
    assert (e.type, e.flight, e.before.isoformat(), e.after.isoformat()) == (
        "flight_arrival_changed", "KE1207", "2027-05-24T18:00:00+09:00", "2027-05-24T20:30:00+09:00")
    assert "18:00에서 20:30" in e.body and "제주 도착 예정 18:00 → 20:30" in e.body  # 관문 형식 + 근거 원문
    assert gate_in(e, state)["pass"]


def test_rule_read_mail_never_calls_model():
    e, _ = gmail.to_event(gmail.parse_mail((gmail.EMAILS / "06-ke1207-delay.eml").read_bytes(), gmail.load_senders()),
                          load_trip_state(), read=reader())  # 각본이 비어 있다: 부르면 실패
    assert e.type == "flight_arrival_changed"


def test_unverified_sender_never_calls_model():
    assert gmail.to_event(notice(ARROW, verified=False), load_trip_state(), read=reader()) == (None, "여행 소식 아님")


@pytest.mark.parametrize("bad", [
    {**TIME_CHANGE, "after": v("20:30", "제주 도착 예정 20:30")},  # 원문에 없는 인용
    {**TIME_CHANGE, "after": v("오후 8:30", "제주 도착 예정 18:00 → 20:30")},  # 인용에 없는 값(바꿔 적음)
])
def test_made_up_values_are_held(bad):
    state = load_trip_state()
    e, why = gmail.to_event(notice(ARROW), state, read=reader(bad))
    assert (e.type, why) == ("flight_mail_unread", "시각 변경 값 확인 필요(보류)")
    assert gate_in(e, state) == {"pass": False, "decision": "hold", "reason": "항공사 메일 · 직접 확인 필요"}


def test_model_read_departure_change_is_still_held():
    """모델이 출발 시각을 도착으로 옮겨도 규칙과 같은 검사(원래 도착 시각 일치)로 보류된다."""
    text = "운항편: KE1207 (5월 24일)\n출발 16:55 → 19:25"
    wrong = {**TIME_CHANGE, "before": v("16:55", "출발 16:55 → 19:25"), "after": v("19:25", "출발 16:55 → 19:25")}
    e, _ = gmail.to_event(notice(text), load_trip_state(), read=reader(wrong))
    assert e.type == "flight_change_unclear"


@pytest.mark.parametrize(("kind", "event_type", "reason"), [
    ("cancelled", "flight_cancelled", "항공편 결항 · 직접 확인 필요"),
    ("rebooked", "flight_rebooked", "다른 편으로 변경 · 직접 확인 필요"),
    ("booking_cancelled", "booking_cancelled", "항공권 예약 취소 · 직접 확인 필요"),
])
def test_other_flight_news_is_held(kind, event_type, reason):
    state = load_trip_state()
    text = "운항편: KE1207 (5월 24일)\n해당 항공편 운항 계획이 바뀌었습니다."
    e, _ = gmail.to_event(notice(text), state, read=reader({"kind": kind, "flight": v("KE1207", "운항편: KE1207 (5월 24일)")}))
    assert e.type == event_type and gate_in(e, state)["reason"] == reason


def test_unrelated_mail_is_dropped():
    assert gmail.to_event(notice("마일리지 적립 안내 5월 24일"), load_trip_state(),
                          read=reader({"kind": "unrelated"})) == (None, "여행 소식 아님")


def test_no_recording_is_held():
    """공개 서버: 키가 없고 녹화에도 없으면 모델을 부르지 않고 보류한다."""
    class Missing:
        def invoke(self, _):
            raise CacheMiss("no recording")
    r = mail_read.Reader.__new__(mail_read.Reader)
    r.structured, r.memo = Missing(), {}
    r.observer = None
    e, why = gmail.to_event(notice(ARROW), load_trip_state(), read=r)
    assert (e.type, why) == ("flight_mail_unread", "항공사 메일 읽기 실패(보류)")


def test_model_sees_only_flight_lines_with_reference_masked():
    text = mail_read.shown(notice(ARROW + "\n문의: 고객센터로 연락 주세요"))
    assert "ZX9Q1A" not in text and "예약번호: ***" in text
    assert "고객님 안녕하세요" not in text and "고객센터" not in text
    assert "운항편: KE1207 (5월 24일)" in text and "제주 도착 예정 18:00 → 20:30" in text


def test_booking_mail_in_other_format_becomes_trip_flight():
    text = "Your itinerary\nFlight KE1207 on May 24\nGimpo (GMP) 16:55 → Jeju (CJU) 18:00\nBooking reference: ZX9Q1A"
    route = "Gimpo (GMP) 16:55 → Jeju (CJU) 18:00"
    read = reader({"kind": "booking", "flight": v("KE1207", "Flight KE1207 on May 24"), "date": v("May 24", "Flight KE1207 on May 24"),
                   "depart": v("16:55", route), "arrive": v("18:00", route), "origin": v("Gimpo (GMP)", route),
                   "destination": v("Jeju (CJU)", route)})
    mail = notice(text, received="2027-05-01T09:00")
    assert gmail.to_event(mail, load_trip_state(), read=read) == (None, "예약 메일(#113 예약 카드에서 읽음)")
    assert gmail.flight_booking(mail, "Asia/Seoul", read=read) == {  # 같은 메일은 모델을 한 번만 부른다(각본 1개)
        "flight": "KE1207", "departure_airport": "GMP", "location": "CJU",
        "depart": "2027-05-24T16:55:00+09:00", "arrive": "2027-05-24T18:00:00+09:00"}


def test_shipped_recordings_replay_demo_mails():
    """시연 메일 2통은 녹화가 저장소에 있다: 키 없이(공개 서버처럼) 같은 결과. 네트워크를 쓰지 않는다."""
    from langchain_openai import ChatOpenAI

    from reroute.agent import config
    from reroute.agent.cache import FileLLMCache

    read = mail_read.Reader(ChatOpenAI(model=config.RECORDED_MODEL, api_key="cached-mode", cache=FileLLMCache(read_only=True)))
    senders, state = gmail.load_senders(), load_trip_state()
    arrow, itinerary = (gmail.parse_mail((gmail.EMAILS / "model" / name).read_bytes(), senders)
                        for name in ("20-ke1207-arrow.eml", "21-ke1207-itinerary-en.eml"))
    e, _ = gmail.to_event(arrow, state, read=read)
    assert (e.type, e.before.isoformat(), e.after.isoformat()) == (
        "flight_arrival_changed", "2027-05-24T18:00:00+09:00", "2027-05-24T20:30:00+09:00")
    assert gmail.flight_booking(itinerary, state.tz, read=read) == {
        "flight": "KE1207", "departure_airport": "GMP", "location": "CJU",
        "depart": "2027-05-24T16:55:00+09:00", "arrive": "2027-05-24T18:00:00+09:00"}
    assert "QX7R2P" not in mail_read.shown(arrow)  # 예약번호는 모델에 가지 않았다


def test_personal_lines_are_not_shown():
    """예약자·연락처 줄은 빼고, 남은 줄의 전화번호·이메일은 가린다(#158 리뷰)."""
    text = ("예약자: 홍길동 님\n연락처 010-1234-5678 예약 확인\n"
            "예약 변경 문의는 help@airline.example 또는 02-123-4567 (운항 관련)\n" + ARROW)
    seen = mail_read.shown(notice(text))
    assert "홍길동" not in seen and "1234-5678" not in seen and "help@airline" not in seen and "123-4567" not in seen
    assert "예약번호: ***" in seen and "제주 도착 예정 18:00 → 20:30" in seen and "예약 변경 문의는 *** 또는 ***" in seen


def test_mail_without_flight_or_time_skips_model():
    """편명·시각이 없는 확인된 발신자 메일(광고 등)은 모델을 부르지 않는다: 녹화 없음 보류가 되지 않는다."""
    ad = notice("대한항공 마일리지 특가 안내\n5월 출발 제주 노선 할인 예약을 확인하세요.")
    assert gmail.to_event(ad, load_trip_state(), read=reader()) == (None, "여행 소식 아님")
