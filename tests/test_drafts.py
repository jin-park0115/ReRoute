"""#7 결과물 초안: S1 첫 이벤트로 3종 생성, 인용은 원문 부분 문자열 그대로."""

from datetime import datetime, timedelta

import pytest

from reroute.agent.drafts import build_drafts
from reroute.tools.alternatives import find_alternatives
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import load_scenario, load_trip_state

S1 = load_scenario("S1")
AIRLINE, _, VENDOR = S1
CAR_NEW = datetime.fromisoformat("2027-05-25T09:00:00+09:00")  # #12가 new_times로 줄 값(테스트 입력)


def _inputs(sources_from=(AIRLINE,)):
    state = load_trip_state()
    impact = propagate_delay(state, AIRLINE)
    impact.new_times["CAR-1"] = CAR_NEW
    alt = next(a for a in find_alternatives(state, impact, {}) if a.passed)
    sources = {e.source_record_id: e.body for e in sources_from}
    return state, impact, alt, sources


def _by_kind(drafts):
    return {d.kind: d for d in drafts}


def test_s1_builds_three_drafts_with_verbatim_citations():
    state, impact, alt, sources = _inputs()
    drafts = build_drafts(AIRLINE, state, impact, alt, sources)

    assert [d.kind for d in drafts] == ["schedule_diff", "vendor_request", "late_notice"]
    for d in drafts:
        assert d.citations
        for c in d.citations:
            assert c.quote and c.quote in sources[c.source_record_id]
    assert drafts[0].citations[0].quote == "18:00에서 20:30"


def test_s1_texts_use_computed_times():
    state, impact, alt, sources = _inputs()
    d = _by_kind(build_drafts(AIRLINE, state, impact, alt, sources))

    assert "오늘 19:00 → 내일 09:00 요청 예정" in d["schedule_diff"].text
    assert "렌터카 → 택시, 오늘 21:40 도착 예상 (약 42,000원)" in d["schedule_diff"].text
    assert "내일 09:00" in d["vendor_request"].text
    assert "20:30" in d["late_notice"].text and "20:45" in d["late_notice"].text


def test_vendor_request_needs_confirmation_and_no_invented_reservation():
    state, impact, alt, sources = _inputs()
    vr = _by_kind(build_drafts(AIRLINE, state, impact, alt, sources))["vendor_request"]

    assert vr.needs_vendor_confirmation
    assert "확정" not in vr.text
    assert "BR-" not in vr.text  # 항공사 원문만 있을 때는 예약번호를 지어내지 않는다
    assert "확인 필요" in vr.text


def test_vendor_request_quotes_reservation_when_source_has_it():
    state, impact, alt, sources = _inputs(sources_from=(AIRLINE, VENDOR))
    vr = _by_kind(build_drafts(AIRLINE, state, impact, alt, sources))["vendor_request"]

    reservation = [c for c in vr.citations if c.source_record_id == VENDOR.source_record_id]
    assert [c.quote for c in reservation] == ["예약 BR-0524"]
    assert "예약 BR-0524" in vr.text


@pytest.mark.parametrize("sources", [{}, {AIRLINE.source_record_id: "본문에 시각이 없음"}])
def test_no_source_means_no_drafts(sources):
    state, impact, alt, _ = _inputs()
    assert build_drafts(AIRLINE, state, impact, alt, sources) == []


def test_hotel_notice_only_when_checkin_deadline_at_risk():
    state, impact, alt, sources = _inputs()
    assert "hotel_notice" not in _by_kind(build_drafts(AIRLINE, state, impact, alt, sources))

    late = alt.model_copy(update={"arrive": datetime.fromisoformat("2027-05-24T23:30:00+09:00")})
    hotel = _by_kind(build_drafts(AIRLINE, state, impact, late, sources))["hotel_notice"]
    assert hotel.needs_vendor_confirmation and hotel.citations


def test_same_input_same_output():
    args = _inputs()
    assert build_drafts(AIRLINE, *args) == build_drafts(AIRLINE, *args)


def test_notice_received_days_before_uses_dates_not_today():
    """여행 며칠 전에 받은 지연 소식의 초안에 '오늘'이라고 쓰지 않는다."""
    state, impact, alt, sources = _inputs()
    early = AIRLINE.model_copy(update={"occurred_at": AIRLINE.occurred_at - timedelta(days=5)})
    texts = [d.text for d in build_drafts(early, state, impact, alt, sources)]
    assert not any("오늘" in t or "내일" in t for t in texts)
    assert "05/24 20:30으로 늦어져서" in texts[2] and "05/25 09:00" in texts[1]
    del impact.new_times["CAR-1"]
    assert "05/25 영업 시작" in build_drafts(early, state, impact, alt, sources)[1].text
