"""하위 모델의 인용 실패와 상위 모델의 재검증을 예제 원문으로 재현한다."""

import json
from unittest.mock import Mock, call

import pytest

from reroute.agent.agent import AgentOutput
from reroute.gates.citations import (
    CitationDecision,
    check_model_citations,
    classify_citation_failure,
    filter_drafts,
    required_source_ids,
    verify_citations,
)
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Citation, Draft

SOURCES = {"booking": "제주공항점 20시 마감"}
CONTEXT = {"reservation_id": "BR-0524", "branch": "제주공항점", "date": "2027-05-24"}


def cite(quote, key="booking"):
    return Citation(source_record_id=key, quote=quote)


@pytest.mark.parametrize(("citations", "action", "reason"), [
    ([cite("20시 마감")], "continue", "verified"),
    ([], "retry", "no_citations"),
    ([cite("  ")], "retry", "empty_quote"),
    ([cite("21시 마감")], "retry", "quote_not_found"),
    ([cite("20시 마감", "invented-id")], "retry", "wrong_source_id"),
])
def test_small_model_has_access_to_the_required_source(citations, action, reason):
    report = verify_citations({"citations": citations}, SOURCES)
    result = classify_citation_failure(
        report, origin="small", sources=SOURCES, required_source_ids={"booking"},
        source_record_ids=[c.source_record_id for c in citations],
    )
    assert result == CitationDecision(action, reason)


@pytest.mark.parametrize("sources", [{}, {"other": "20시 마감"}, {"booking": "　\n"}])
def test_unavailable_source_is_not_a_wrong_model_id(sources):
    report = verify_citations({"citations": [cite("20시 마감", "invented-id")]}, sources)
    result = classify_citation_failure(
        report, origin="small", sources=sources, required_source_ids={"booking"},
    )
    assert result == CitationDecision("ask", "missing_source")


@pytest.mark.parametrize(("ids", "reason"), [
    (None, "context_mismatch"), (set(), "missing_source"), ({"booking", "event"}, "missing_source"),
])
def test_unresolved_target_or_missing_second_source_precedes_quote_error(ids, reason):
    report = verify_citations({"citations": [cite("21시 마감")]}, SOURCES)
    result = classify_citation_failure(report, origin="small", sources=SOURCES, required_source_ids=ids)
    assert result == CitationDecision("ask", reason)


@pytest.mark.parametrize("field", ["reservation_id", "branch", "date"])
def test_other_booking_blocks_mixed_failures_in_either_order(field):
    sources = {**SOURCES, "other": "다른 예약 19시 마감"}
    contexts = {"booking": CONTEXT, "other": {**CONTEXT, field: "다른 값"}}
    citations = [cite("21시 마감"), cite("19시 마감", "other"), cite("누락", "unknown")]
    for group in (citations, citations[::-1]):
        draft = Draft(kind="vendor_request", text="업체 문의", citations=group)
        allowed, reports = filter_drafts([draft], sources, context=CONTEXT, source_contexts=contexts)
        assert not allowed
        result = classify_citation_failure(
            reports[0], origin="small", sources=sources, required_source_ids={"booking"},
        )
        assert result == CitationDecision("ask", "context_mismatch")


def test_optional_failure_does_not_discard_verified_evidence_or_trigger_retry():
    good, bad = cite("20시 마감"), cite("21시 마감")
    allowed, reports = filter_drafts(
        [Draft(kind="vendor_request", text="문의", citations=[good])], SOURCES,
    )
    assert allowed and reports[0]["ok"]
    report = verify_citations({"citations": [bad]}, SOURCES)
    result = classify_citation_failure(
        report, origin="small", sources=SOURCES, required_source_ids={"booking"}, required=False,
    )
    assert result == CitationDecision("continue", "optional_excluded")
    assert not report["ok"]
    assert allowed[0].citations == [good]


def test_code_draft_stays_blocked_with_no_model_retry():
    bad = Draft(kind="vendor_request", text="업체 문의", citations=[cite("21시 마감")])
    allowed, reports = filter_drafts([bad], SOURCES)
    result = classify_citation_failure(
        reports[0], origin="code", sources=SOURCES, required_source_ids={"booking"},
    )
    assert not allowed
    assert result == CitationDecision("hold", "quote_not_found")


@pytest.mark.parametrize("missing", [[], [None], [{"reason": "new_failure"}]])
def test_unknown_failure_is_not_retryable(missing):
    result = classify_citation_failure(
        {"ok": False, "missing": missing}, origin="small", sources=SOURCES, required_source_ids={"booking"},
    )
    assert result == CitationDecision("hold", "invalid_report")


@pytest.mark.parametrize(("second_quote", "final_action"), [("20시 마감", "continue"), ("22시 마감", "hold")])
def test_fake_model_rechecks_once_and_only_displays_verified_evidence(second_quote, final_action):
    # 연동 전 가상 실험. 모델의 필수 인용만 바꾸고, 원문과 검증 조건은 고정한다.
    model = Mock(side_effect=[
        AgentOutput(decision="intervene", reason="마감 확인", citations=[cite(quote)])
        for quote in ("21시 마감", second_quote)
    ])
    decisions = []
    for origin in ("small", "large"):
        output = model(origin)
        report = verify_citations({"citations": output.citations}, SOURCES)
        result = classify_citation_failure(
            report, origin=origin, sources=SOURCES, required_source_ids={"booking"},
            source_record_ids=[c.source_record_id for c in output.citations],
        )
        decisions.append(result)
        if result.action != "retry":
            break

    assert model.call_args_list == [call("small"), call("large")]
    assert decisions[0] == CitationDecision("retry", "quote_not_found")
    assert decisions[1].action == final_action
    draft = Draft(kind="vendor_request", text="마감 시각 문의", citations=output.citations)
    visible, _ = filter_drafts([draft], SOURCES)
    if final_action == "continue":
        assert visible == [draft]
        assert visible[0].citations == [cite("20시 마감")]
    else:
        assert not report["ok"]
        assert not visible


@pytest.mark.parametrize(("ids", "origin", "action"), [
    ({"booking"}, "small", "retry"), ({"notice", "booking"}, "small", "retry"),
    ({"booking"}, "large", "hold"), ({"booking"}, "code", "hold"),
])
def test_correct_notice_does_not_cover_a_required_booking(ids, origin, action):
    sources = {**SOURCES, "notice": "도착 20:30"}
    draft = Draft(kind="schedule_diff", text="변경", citations=[cite("도착 20:30", "notice")])
    _, reports = filter_drafts([draft], sources)
    assert reports[0]["ok"]
    result = classify_citation_failure(reports[0], origin=origin, sources=sources, required_source_ids=ids)
    assert result == CitationDecision(action, "required_not_cited")


def test_bare_ok_without_cited_ids_is_not_proof():
    report = verify_citations({"citations": [cite("20시 마감")]}, SOURCES)
    result = classify_citation_failure(report, origin="small", sources=SOURCES, required_source_ids={"booking"})
    assert result == CitationDecision("hold", "invalid_report")


@pytest.mark.parametrize("extra", [cite("잘못된 시각", "notice"), cite("21시 마감")])
def test_verified_booking_survives_an_extra_bad_quote(extra):
    sources = {**SOURCES, "notice": "도착 20:30"}
    for group in ([cite("20시 마감"), extra], [extra, cite("20시 마감")]):
        report = verify_citations({"citations": group}, sources)
        result = classify_citation_failure(report, origin="small", sources=sources,
                                           required_source_ids={"booking"},
                                           source_record_ids=[c.source_record_id for c in group])
        assert result == CitationDecision("continue", "optional_excluded")


def test_wrong_reservation_on_code_draft_never_asks_user():
    draft = Draft(kind="vendor_request", text="요청", citations=[cite("20시 마감")])
    allowed, reports = filter_drafts([draft], SOURCES, context=CONTEXT,
                                     source_contexts={"booking": {**CONTEXT, "branch": "다른 지점"}})
    assert not allowed
    result = classify_citation_failure(reports[0], origin="code", sources=SOURCES, required_source_ids={"booking"})
    assert result == CitationDecision("hold", "context_mismatch")


def model_inputs(sid):
    state, events = load_scenario_inputs(sid)
    notice = events[0]
    return {"event": notice, "state": state, "impact": propagate_delay(state, notice), "decision": "intervene",
            "sources": {notice.source_record_id: notice.body}, "source_contexts": {}}


@pytest.mark.parametrize("sid", ["S8", "S9", "S17", "E34"])
def test_first_notice_needs_no_unseen_future_booking(sid):
    inputs = model_inputs(sid)
    notice = inputs["event"]
    assert required_source_ids(**inputs) == {notice.source_record_id}
    good = cite(notice.body, notice.source_record_id)
    check = check_model_citations([good], origin="small", **inputs)
    assert check.verified == [good] and not check.retry_errors
    assert json.loads(json.dumps(check.decision.to_dict())) == {"action": "continue", "reason": "verified"}
    retry = check_model_citations([], origin="small", **inputs)
    assert retry.decision == CitationDecision("retry", "no_citations")
    assert retry.retry_errors == [{"source_record_id": notice.source_record_id, "reason": "no_citations"}]
    assert check_model_citations([], origin="large", **inputs).decision.action == "hold"


def two_rentals(sid):
    inputs = model_inputs(sid)
    for car in inputs["state"].items:
        if car.type == "rental":
            key = "mail-" + car.id
            inputs["sources"][key] = f"예약 {car.reservation_id} 접수"
            inputs["source_contexts"][key] = {"trip_id": inputs["state"].trip_id, "item": car.id, "date": "2027-05-24"}
    return inputs


def test_two_risks_require_distinct_sources_and_only_report_missing_booking():
    inputs = two_rentals("S18")
    notice = inputs["event"]
    assert required_source_ids(**inputs) == {notice.source_record_id, "mail-CAR-1", "mail-CAR-2"}
    first = [cite(notice.body, notice.source_record_id), cite("예약 BR-0524", "mail-CAR-1")]
    result = check_model_citations(first, origin="small", **inputs)
    assert result.decision == CitationDecision("retry", "required_not_cited")
    assert not result.verified
    assert result.retry_errors == [{"source_record_id": "mail-CAR-2", "reason": "required_not_cited"}]
    fixed = [*first, cite("예약 HB-2202", "mail-CAR-2")]
    assert check_model_citations(fixed, origin="large", **inputs).verified == fixed


def test_foreign_ids_and_quotes_never_enter_retry_or_log():
    inputs = two_rentals("S17")
    notice = inputs["event"]
    assert required_source_ids(**inputs) == {notice.source_record_id, "mail-CAR-2"}
    good = [cite(notice.body, notice.source_record_id), cite("접수", "mail-CAR-2")]
    other = cite("예약 BR-0524", "mail-CAR-1")
    bad = cite("비밀 문구", "타인ID")
    check = check_model_citations([*good, other, bad], origin="small", **inputs)
    assert check.verified == good and check.decision.action == "continue"
    retry = check_model_citations([good[0], bad], origin="small", **inputs)
    assert retry.retry_errors == [{"source_record_id": "mail-CAR-2", "reason": "required_not_cited"}]
    assert retry.decision.to_dict() == {"action": "retry", "reason": "required_not_cited"}
    for group in ([other, bad], [bad, other]):
        result = check_model_citations(group, origin="small", **inputs)
        assert result.decision == CitationDecision("ask", "context_mismatch")
        assert not result.verified and not result.retry_errors


def test_missing_notice_or_ambiguous_booking_cannot_be_repaired_by_model():
    inputs = two_rentals("S17")
    inputs["sources"].pop(inputs["event"].source_record_id)
    assert check_model_citations([], origin="small", **inputs).decision == CitationDecision("ask", "missing_source")
    inputs["source_contexts"]["duplicate"] = inputs["source_contexts"]["mail-CAR-2"]
    inputs["sources"]["duplicate"] = inputs["sources"]["mail-CAR-2"]
    assert required_source_ids(**inputs) is None
    assert check_model_citations([], origin="small", **inputs).decision == CitationDecision("ask", "context_mismatch")


def test_non_intervention_drops_optional_errors_without_retry():
    inputs = model_inputs("S8")
    inputs["decision"] = "hold"
    assert required_source_ids(**inputs) == set()
    result = check_model_citations([cite("오류")], origin="small", **inputs)
    assert result.decision.action == "continue" and not result.verified and not result.retry_errors


def test_mixed_failures_reveal_only_required_ids_and_fixed_reasons():
    inputs = two_rentals("S18")
    notice = inputs["event"]
    group = [cite("다른 정보", "mail-CAR-1"), cite("   ", notice.source_record_id), cite("원문", "타인ID")]
    for citations in [group, group[::-1]]:
        result = check_model_citations(citations, origin="small", **inputs)
        assert result.decision == CitationDecision("retry", "empty_quote")
        assert {r["source_record_id"]: r["reason"] for r in result.retry_errors} == {
            notice.source_record_id: "empty_quote", "mail-CAR-1": "quote_not_found",
            "mail-CAR-2": "required_not_cited",
        }
        assert not result.verified
        failed = check_model_citations(citations, origin="large", **inputs)
        assert failed.decision.action == "hold" and not failed.retry_errors and not failed.verified


@pytest.mark.parametrize("field", ["trip_id", "date", "item", "reservation_id", "branch"])
def test_wrong_booking_metadata_is_not_a_required_id_or_a_visible_quote(field):
    inputs = two_rentals("S17")
    notice = inputs["event"]
    car = next(c for c in inputs["state"].items if c.id == "CAR-2")
    car.branch = "제주점"
    meta = inputs["source_contexts"]["mail-CAR-2"]
    meta["branch"] = car.branch
    meta[field] = "다른 값"
    assert required_source_ids(**inputs) == {notice.source_record_id}
    good = cite(notice.body, notice.source_record_id)
    result = check_model_citations([good, cite("접수", "mail-CAR-2")], origin="small", **inputs)
    assert result.decision == CitationDecision("continue", "optional_excluded")
    assert result.verified == [good]
