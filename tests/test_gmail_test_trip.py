"""Gmail 테스트 예약과 날짜 없는 안내가 같은 일정에 들어간다."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

from reroute import api, gmail_api
from reroute.pipeline import gmail

BODIES = [
    (
        "항공권 예약 확정",
        "편명: RR901 김포(GMP) → 제주(CJU)\n출발: 2027년 1월 15일 09:30\n도착: 2027년 1월 15일 10:40\n예약번호: TEST-FLY-901",
    ),
    (
        "항공권 예약 확정",
        "편명: RR902 제주(CJU) → 김포(GMP)\n출발: 2027년 1월 17일 16:30\n도착: 2027년 1월 17일 17:40\n예약번호: TEST-FLY-902",
    ),
    (
        "렌터카 예약 확정",
        "예약번호: TEST-CAR-015\n지점: 제주공항점\n인수: 2027년 1월 15일 11:40\n반납: 2027년 1월 17일 14:30",
    ),
    (
        "숙소 예약 확정",
        "예약번호: TEST-STAY-015\n숙소: 서귀포 숙소\n체크인: 2027년 1월 15일 16:00\n체크아웃: 2027년 1월 17일 10:30",
    ),
    (
        "식당 예약 확정",
        "예약번호: TEST-DINE-016\n매장: 오마카세\n예약 경로: 캐치테이블\n방문: 2027년 1월 16일 12:30",
    ),
    ("식당 안내", "식당 예약번호: TEST-DINE-016\n10분 전에 도착해 주세요."),
]


def trip_mails():
    mails = []
    for i, (title, content) in enumerate(BODIES):
        confirmation = "예약이 확정되었습니다.\n" if title.endswith("확정") else ""
        mails.append(
            gmail.Mail(
                record_id=f"test-{i}",
                sender="테스트",
                verified=True,
                subject="[ReRoute 테스트] " + title,
                text=f"[ReRoute 연동 테스트]\n{confirmation}{content}",
                received_at=datetime.now(UTC),
            )
        )
    return mails


def test_public_itinerary_only_uses_verified_marked_mail(monkeypatch):
    monkeypatch.setenv("GMAIL_PUSH_ENABLED", "1")
    inbox = gmail_api.Inbox(bookings=True, public_test_only=True)
    mails = trip_mails()
    inbox.receive([*mails[:4], mails[4].model_copy(update={"verified": False}), mails[5]])
    assert inbox.test_trip.snapshot() is None
    inbox.receive(
        [
            mails[4],
            mails[5].model_copy(
                update={"subject": "개인 안내", "text": mails[5].text.replace("10분", "90분")}
            ),
        ]
    )
    with patch.object(gmail_api, "_public_flight_inbox", inbox):
        result = TestClient(api.app).get("/gmail/public-flight")
    assert result.status_code == 200
    data = result.json()
    assert data["arrival"] is None
    assert data["booking"]["flight"] == "RR901"
    assert data["itinerary"]["inbound"]["flight"] == "RR902"
    assert data["itinerary"]["items"][2]["notices"] == ["10분 전에 도착해 주세요."]
    assert "TEST-DINE" not in result.text


def test_delay_updates_itinerary_and_flags_only_affected_reservations(monkeypatch):
    monkeypatch.setenv("GMAIL_PUSH_ENABLED", "1")
    inbox = gmail_api.Inbox(bookings=True, public_test_only=True)
    mails = trip_mails()
    delay = mails[0].model_copy(
        update={
            "record_id": "delay",
            "received_at": mails[0].received_at + timedelta(minutes=5),
            "subject": "[ReRoute 테스트] RR901편 도착 시각 변경 안내",
            "text": (
                "[ReRoute 연동 테스트]\n2027년 1월 15일 RR901편 제주 도착 예정 시각이 "
                "10:40에서 12:40으로 변경되었습니다.\n예약번호: TEST-FLY-901"
            ),
        }
    )
    wrong = delay.model_copy(
        update={"record_id": "wrong", "text": delay.text.replace("1월 15일", "1월 16일")}
    )
    with patch.object(gmail_api, "_public_flight_inbox", inbox):
        client = TestClient(api.app)
        inbox.receive([wrong, delay.model_copy(update={"verified": False})])
        inbox.receive(mails)
        assert client.get("/gmail/public-flight").json()["arrival"] is None
        inbox.receive([delay, delay])
        trip = client.get("/gmail/public-flight").json()
        assert trip["arrival"] == "2027-01-15T12:40:00+09:00"
        assert trip["booking"]["arrive"] == "2027-01-15T10:40:00+09:00"
        rental, hotel, restaurant = trip["itinerary"]["items"]
        assert rental["at"] == "2027-01-15T11:40:00+09:00"
        assert rental["impact"]["status"] == "conflict"
        assert "늦은 인수" in rental["impact"]["proposal"]
        assert hotel["impact"]["status"] == "review"
        assert restaurant["impact"] is None
        corrected = delay.model_copy(
            update={
                "record_id": "corrected",
                "received_at": delay.received_at + timedelta(minutes=5),
                "text": delay.text.replace("10:40에서 12:40으로", "12:40에서 10:40으로"),
            }
        )
        inbox.receive([corrected])
        assert client.get("/gmail/public-flight").json()["arrival"] is None
