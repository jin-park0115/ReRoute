import pytest

from reroute.gates.citations import filter_drafts, verify_citations
from reroute.tools.loader import load_scenario
from reroute.types import Citation, Draft, Impact


def draft(key, quote):
    return Draft(kind="schedule_diff", text="변경 일정",
                 citations=[Citation(source_record_id=key, quote=quote)])


def test_s1_event_and_computed_time_have_separate_provenance():
    event = load_scenario("S1")[0]
    key = event.source_record_id
    sources = {key: event.body}
    valid = draft(key, "18:00에서 20:30")
    computed = draft(key, "21:05")
    impact = Impact(at_risk=["CAR-1"], calc_steps=["20:50 + 셔틀 15분 = 21:05 카운터"])
    visible, log = filter_drafts([valid, computed], sources, impact=impact)
    assert visible == [valid]
    assert log[0]["calc_steps"] == impact.calc_steps
    assert log[0]["source_record_ids"] == [key]
    assert log[1]["missing"] == [{"source_record_id": key, "reason": "quote_not_found"}]
    assert not log[1]["calc_steps"]


@pytest.mark.parametrize("field", ["reservation_id", "branch", "date"])
def test_even_exact_match_requires_right_context(field):
    expected = {"reservation_id": "BR-0524", "branch": "제주공항점", "date": "2027-05-24"}
    source = {"msg": "픽업 19:00"}
    item = draft("msg", "픽업 19:00")
    assert verify_citations(item, source, context=expected, source_contexts={"msg": expected})["ok"]
    for metadata in ({}, {"msg": {**expected, field: "다른 예약"}}):
        result = verify_citations(item, source, context=expected, source_contexts=metadata)
        assert result["missing"][0]["reason"] == "context_mismatch"


def test_missing_input_or_partial_bad_citation_blocks_whole_draft():
    assert not verify_citations({}, {})["ok"]
    item = draft("ok", "원문")
    item.citations.append(Citation(source_record_id="other", quote="원문"))
    visible, log = filter_drafts([item], {"ok": "원문"})
    assert not visible
    assert log[0]["missing"] == [{"source_record_id": "other", "reason": "missing_source"}]
    assert not verify_citations(draft("ok", "  "), {"ok": "원문"})["ok"]


def test_whitespace_quotes_width_and_numeric_boundaries():
    source = {"id": "예약   “ＢＲ－０５２４”\n도착 ２１：０５"}
    assert verify_citations(draft("id", '예약 "BR-0524" 도착 21:05').model_dump(), source)["ok"]
    assert not verify_citations(draft("id", "1:05"), source)["ok"]
    assert not verify_citations(draft("id", "BR-052"), source)["ok"]
