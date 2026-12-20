"""읽기 도구 3종 (#6): 원문·상태·사용자 정책을 에이전트가 스스로 읽는다."""

from reroute.tools import policy
from reroute.types import Event, TripState

# shortcut: 프로세스 안 dict, 이벤트가 들어올 때 등록. 재시작하면 사라짐 → 저장소(#16)가 생기면 교체
_RECORDS: dict[str, dict] = {}


def register_event(event: Event) -> None:
    """agent.run이 이벤트를 받을 때 원문(발신자·본문·시각)을 쌓아 둔다."""
    _RECORDS[event.source_record_id] = {
        "source_record_id": event.source_record_id,
        "sender": getattr(event, "sender", None),
        "received_at": event.occurred_at.isoformat(),
        "body": getattr(event, "body", None),
        # 검증용 문맥은 read_email의 반환값과 분리한다.
        "_booking": {
            "trip_id": event.trip_id, "item": getattr(event, "item", None),
            "branch": getattr(event, "branch", None), "date": getattr(event, "date", None),
            "reservation_id": getattr(event, "reservation_id", None),
        } if event.sender_verified and event.source in ("email", "vendor_reply") else {},
    }


def sources() -> dict[str, str]:
    """초안 인용용 {source_record_id: 본문}. 본문이 있는 원문만."""
    return {rid: r["body"] for rid, r in _RECORDS.items() if r["body"]}


def booking_contexts() -> dict[str, dict]:
    """발신자가 확인된 예약 원문의 소속 정보만 반환한다."""
    return {key: record["_booking"].copy() for key, record in _RECORDS.items() if record.get("_booking")}


def make_read_tools(state: TripState, current_event_id: str | None = None) -> list:
    def read_email(source_record_id: str) -> dict:
        """원문 메일·문자의 발신자·수신 시각·본문을 읽는다. 결정 근거를 인용하기 전에 source_record_id로 확인."""
        record = _RECORDS.get(source_record_id)
        return {k: v for k, v in record.items() if k != "_booking"} if record else {"error": "원문 없음"}

    def get_trip_state() -> dict:
        """현재 여행 상태: 일정 항목·리비전·이동 구간·이전 제안·이미 받은 소식(notified). 이번 이벤트는 notified에 없다."""
        # 장소 되돌리기에 쓰는 이전 주소·좌표는 모델이 읽을 필요가 없다.
        data = state.model_dump(mode="json", exclude={"schedule_log": {"__all__": {"before_place"}}})
        # 관문(#17)이 이번 이벤트를 먼저 notified에 적어 둔다. 보여 주면 모델이 자기 자신을 중복으로 오해한다
        # 실시간 날씨의 시간별 원자료는 코드가 대안별로 비교한다. 모델 입력에는 넣지 않는다.
        data["notified"] = [n for n in data["notified"]
                            if n.get("event_id") != current_event_id and not n.get("weather_item")]
        return data

    def get_user_policy() -> dict:
        """사용자 기준: 지출 한도·환승·짐·꼭 지킬 일정과 지난 선호 기록. 대안을 고를 때 확인."""
        return policy.get_user_policy(state)  # #14 형식: traveler 필드 + preferences_log (복사본)

    return [read_email, get_trip_state, get_user_policy]
