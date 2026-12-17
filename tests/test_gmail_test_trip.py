"""Gmail 테스트 예약과 날짜 없는 안내가 같은 일정에 들어간다."""

from datetime import UTC, datetime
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


def test_public_itinerary_only_uses_verified_marked_mail(monkeypatch):
    monkeypatch.setenv("GMAIL_PUSH_ENABLED", "1")
    inbox = gmail_api.Inbox(bookings=True, public_test_only=True)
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
