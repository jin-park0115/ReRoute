"""하위 모델의 인용 실패와 상위 모델의 재검증을 예제 원문으로 재현한다."""

from unittest.mock import Mock, call

import pytest

from reroute.agent.agent import AgentOutput
from reroute.gates.citations import (
    CitationDecision,
    classify_citation_failure,
    filter_drafts,
    verify_citations,
)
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
