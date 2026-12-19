"""예약 카드 추출 (#113): 각본 모델(유료 호출 없음)로 읽기 → 코드가 인용 대조·시각 해석·분류."""

from conftest import ScriptedModel
from langchain_core.messages import AIMessage

from reroute.agent import booking_extract as bx
from reroute.pipeline.gmail import read_folder
from reroute.tools.loader import load_trip_state


def v(value, quote):
    return {"value": value, "quote": quote}


# 예약 메일 5통(01~05, 파일 순서)에 대한 모델 답
READINGS = [
    {"kind": "flight", "title": v("KE1207", "편명: KE1207 김포(GMP) → 제주(CJU)"), "flight": v("KE1207", "편명: KE1207 김포(GMP) → 제주(CJU)"),
     "date": v("2027년 5월 24일", "도착: 2027년 5월 24일 18:00"), "time": v("18:00", "도착: 2027년 5월 24일 18:00"),
     "location": v("제주(CJU)", "편명: KE1207 김포(GMP) → 제주(CJU)"), "reservation_id": v("AB12CD", "예약번호: AB12CD")},
    {"kind": "rental", "title": v("바른렌터카 제주공항점", "지점: 바른렌터카 제주공항점"), "date": v("5월 24일", "픽업: 5월 24일 19:00"),
     "time": v("19:00", "픽업: 5월 24일 19:00"), "deadline": v("20:00", "영업시간: 08:00~20:00 (마감 이후 픽업 불가)"),
     "reservation_id": v("BR-0524", "예약번호: BR-0524")},
    {"kind": "hotel", "title": v("해솔 스테이", "제목: 예약 완료: 해솔 스테이 5/24 1박"),  # 실제 모델은 제목 줄을 인용했다
     "date": v("5월 24일", "체크인: 5월 24일 15:00~23:00 (23:00 이후 체크인 불가)"),
     "deadline": v("23:00", "체크인: 5월 24일 15:00~23:00 (23:00 이후 체크인 불가)"),
     "location": v("제주특별자치도 제주시 탑동로 15", "주소: 제주특별자치도 제주시 탑동로 15")},
    {"kind": "ticket", "title": v("제주 박물관", "제주 박물관 입장권 예매가 완료되었습니다."), "date": v("5월 25일", "관람일시: 5월 25일 14:00"),
     "time": v("14:00", "관람일시: 5월 25일 14:00"), "reservation_id": v("MU-5525", "예매번호: MU-5525")},
    {"kind": "event", "title": v("전시", "전시 예약이 확정되었습니다."), "date": v("5월 25일", "관람일: 5월 25일 11:00"),
     "time": v("11:00", "관람일: 5월 25일 11:00"), "location": v("추후 안내", "장소: 추후 안내")},
]


def model(readings):
    return ScriptedModel(messages=iter(
        AIMessage(content="", tool_calls=[{"name": "Reading", "args": r, "id": str(i)}]) for i, r in enumerate(readings)
    ))


def cards(readings=READINGS):
    return bx.extract(read_folder(), load_trip_state(), model(readings))


def test_reference_screen_cards():
    got = {c.title: c for c in cards()}
    assert [c.title for c in got.values() if c.status == "sure"] == ["KE1207", "바른렌터카 제주공항점", "해솔 스테이", "제주 박물관"]
    assert got["KE1207"].at == "2027-05-24T18:00:00+09:00" and got["KE1207"].summary == "5/24 18:00 · 제주(CJU) 도착"
    car = got["바른렌터카 제주공항점"]
    assert (car.at, car.deadline) == ("2027-05-24T19:00:00+09:00", "2027-05-24T20:00:00+09:00")
    assert got["해솔 스테이"].deadline == "2027-05-24T23:00:00+09:00"
    assert got["제주 박물관"].at == "2027-05-25T14:00:00+09:00"
    assert (got["전시"].status, got["전시"].reason) == ("check", "날짜만 겹쳐요 · 지역 정보 없음")


def test_made_up_or_changed_values_are_blanked():
    bad = [dict(r) for r in READINGS]
    bad[1] = {**bad[1], "deadline": v("21:00", "영업시간: 08:00~21:00"),  # 원문에 없는 인용
              "time": v("오후 7시", "픽업: 5월 24일 19:00")}  # 인용엔 없는 값(바꿔 적음)
    car = next(c for c in cards(bad) if c.title == "바른렌터카 제주공항점")
    assert sorted(car.dropped) == ["deadline", "time"] and car.at is None and car.deadline is None
    assert (car.status, car.reason) == ("check", "시각을 못 읽었어요")


def test_outside_trip_dates_excluded():
    state = load_trip_state()
    museum = bx.booking_mails(read_folder(), state)[3]
    later = museum.model_copy(update={"text": "제주 박물관 입장권 예매가 완료되었습니다.\n관람일시: 6월 3일 14:00"})
    reading = bx.Reading.model_validate({"kind": "ticket", "title": v("제주 박물관", "제주 박물관 입장권 예매가 완료되었습니다."),
                                         "date": v("6월 3일", "관람일시: 6월 3일 14:00"), "time": v("14:00", "관람일시: 6월 3일 14:00")})
    assert bx.classify(later, reading, state).status == "excluded"


def test_only_booking_mails_are_read():
    assert len(bx.booking_mails(read_folder(), load_trip_state())) == 5


def test_same_reservation_latest_mail_wins():
    car = next(c for c in cards() if c.title == "바른렌터카 제주공항점")
    older = car.model_copy(update={"id": "older", "summary": "old"})
    mails = {m.record_id: m for m in read_folder()}
    mails["older"] = mails[car.id].model_copy(update={"received_at": mails[car.id].received_at.replace(year=2026)})
    merged = bx.latest_only([older, car], mails)
    assert len(merged) == 1 and merged[0].summary == car.summary and merged[0].revisions == 2
