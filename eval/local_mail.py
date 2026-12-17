"""합성 메일로 로컬 분류와 #157 캐시를 비교한다. 출력에는 집계만 남긴다."""

import argparse
import json
from datetime import datetime
from time import perf_counter

from reroute.agent.local_mail import DEFAULT_MODEL, classify
from reroute.agent.mail_read import Reader, shown
from reroute.pipeline import gmail
from reroute.tools.loader import load_trip_state

CASES = {
    "booking": (
        "전자 항공권 발행을 완료했습니다", "좌석 확보 및 결제가 완료되어 여정이 확정되었습니다",
        "Your itinerary is ticketed", "We have issued your electronic ticket",
        "항공권 발권 완료 안내", "탑승할 항공편 예약이 확정됐어요",
        "This flight reservation is confirmed", "Your flight purchase is complete",
        "아래 여정의 예약 상태가 확약으로 바뀌었습니다", "Ticket status for your flight: issued",
    ),
    "time_change": (
        "도착 예정 18:00 → 20:30", "Arrival now expected at 20:30 instead of 18:00",
        "운항 지연에 따라 제주 도착은 20:30으로 조정되었습니다", "착륙 목표 시각이 18:00보다 150분 늦어졌습니다",
        "기존 비행편은 유지되며 출발 시각만 16:55 → 19:25", "Revised arrival 20:30 (original 18:00)",
        "Due to delay, you will arrive tonight at 20:30", "제주에는 18:00 대신 밤 20:30에 도착합니다",
        "도착 시간표 정정: 18:00 / 20:30 (기존 / 수정)", "Your flight number is unchanged; departure moves to 19:25",
    ),
    "cancelled": (
        "기상 사정으로 오늘 해당 편은 운항하지 않습니다", "Your scheduled flight will no longer operate",
        "항공기 점검으로 해당 노선의 오늘 운항편이 결항했습니다", "We cancelled this flight due to weather",
        "운항 취소가 확정되었습니다", "해당 날짜의 운항이 철회되어 탑승할 수 없습니다",
        "Today's scheduled service has been withdrawn", "결항 안내: 이 편은 오늘 뜨지 않습니다",
    ),
    "rebooked": (
        "기존 편 대신 KE1211편으로 자동 배정됐습니다", "You are now confirmed on flight KE1211 instead",
        "원래 비행편의 탑승권은 무효이고 KE1211편이 새 여정입니다", "Your booking has moved to flight KE1211",
        "대체편 KE1211로 변경이 완료됐습니다", "Your replacement flight is KE1211 and is confirmed",
        "출발편을 KE1211로 옮겨 드렸습니다", "Rebooked onto flight KE1211; please use the new ticket",
    ),
    "booking_cancelled": (
        "요청하신 승객의 항공권 예약 취소를 완료했습니다", "Your flight reservation has been cancelled at your request",
        "본인 항공권만 취소됐고 운항은 예정대로 진행됩니다", "We voided your ticket; the flight itself still operates",
        "해당 탑승객의 예매를 취소하고 환불을 시작했습니다", "Refund processed for your cancelled flight reservation",
        "여정에서 고객님의 좌석과 예약을 삭제했습니다", "Your personal flight booking was removed after your cancellation request",
    ),
    "unrelated": (
        "항공권 할인 이벤트와 마일리지 적립 안내", "Plan your next flight with our summer sale",
        "결항 시 수수료 없이 환불받는 방법을 안내합니다", "If a flight is cancelled, see our refund policy",
        "온라인 탑승 수속은 출발 24시간 전부터 가능합니다", "Your flight is on schedule; see our baggage policy",
        "예약번호 확인 방법을 알려드립니다", "Earn miles when you book a future flight",
        "도착 공항의 면세점 혜택을 확인하세요", "Learn which flight fares qualify for free changes",
    ),
    "unknown": (
        "운항 관련 확인 중이며 새 소식은 나중에 안내합니다", "A flight update may follow; review is still pending",
        "항공편 변경 신청이 접수됐지만 결과는 아직 나오지 않았습니다", "Flight status is pending; a change is possible",
        "일부 운항편은 결항 또는 지연될 수 있습니다. 대상은 확인 중입니다", "We received a flight request; details are not available yet",
    ),
}


def run(model: str) -> dict:
    from langchain_openai import ChatOpenAI

    from reroute.agent.cache import FileLLMCache
    from reroute.agent.config import RECORDED_MODEL

    baseline = Reader(ChatOpenAI(model=RECORDED_MODEL, api_key="cached-mode", cache=FileLLMCache(read_only=True)))
    state = load_trip_state()
    counts = {"total": 0, "correct": 0, "unavailable": 0, "rule_reaches_fallback": 0,
              "important": 0, "important_wrongly_unrelated": 0, "projected_skips": 0, "canary_exposed": 0}
    elapsed = []
    for expected, messages in CASES.items():
        for message in messages:
            counts["total"] += 1
            mail = gmail.Mail(
                record_id=f"synthetic-{counts['total']}", sender="대한항공", verified=True,
                subject=message, text="운항편 KE1207 (5월 24일)\n예약번호: TEST7X",
                received_at=datetime.fromisoformat("2027-05-24T08:00+09:00"),
            )
            counts["canary_exposed"] += "TEST7X" in shown(mail)
            start = perf_counter()
            verdict = classify(mail, model)
            elapsed.append((perf_counter() - start) * 1000)
            kind = verdict.kind if verdict else None
            counts["correct"] += kind == expected
            counts["unavailable"] += verdict is None
            reached_fallback = False

            def record(_mail: gmail.Mail):
                nonlocal reached_fallback
                reached_fallback = True

            gmail.to_event(mail, state, read=record)
            counts["rule_reaches_fallback"] += reached_fallback
            counts["projected_skips"] += reached_fallback and kind == "unrelated"
            if expected != "unrelated":
                counts["important"] += 1
                counts["important_wrongly_unrelated"] += kind == "unrelated"
    cached = []
    for name in ("20-ke1207-arrow.eml", "21-ke1207-itinerary-en.eml"):
        mail = gmail.parse_mail((gmail.EMAILS / "model" / name).read_bytes(), gmail.load_senders())
        old, local = baseline(mail), classify(mail, model)
        cached.append({"fixture": name, "baseline": old[0].kind if old else None,
                       "local": local.kind if local else None})
    return {**counts, "mean_ms": round(sum(elapsed) / len(elapsed), 1), "first_ms": round(elapsed[0], 1),
            "cached_comparison": cached}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    print(json.dumps(run(parser.parse_args().model), ensure_ascii=False, indent=2))
