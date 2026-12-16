"""검증된 원문만 초안에 연결한다. 계산 근거는 원문 인용과 분리한다."""

import re
import unicodedata
from typing import Any, Literal, NamedTuple
from zoneinfo import ZoneInfo

from reroute.tools.timeutil import parse_aware
from reroute.types import Citation, Draft, Impact, TripState

_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).translate(_QUOTES).split())


def _contains(source: str, quote: str) -> bool:
    # 1:05를 21:05에서, BR-0524를 BR-05240에서 잘라 오지 못하게 한다.
    left = r"(?<![0-9])" if quote[0].isdigit() else ""
    right = r"(?![0-9])" if quote[-1].isdigit() else ""
    return re.search(left + re.escape(quote) + right, _normalize(source)) is not None


def verify_citations(
    draft: Draft | dict[str, Any], sources: dict[str, str], *,
    context: dict[str, str] | None = None,
    source_contexts: dict[str, dict[str, str]] | None = None,
    event_source_id: str | None = None,
) -> dict[str, Any]:
    """sources는 현재 예약에 허용된 원문만 받는다.

    여러 예약을 함께 조회한 경우 호출자가 context와 ID별 source_contexts를 지정한다.
    예: reservation_id, branch, date. 요구한 값이 누락되거나 다르면 차단한다.
    """
    citations = draft.citations if isinstance(draft, Draft) else draft.get("citations")
    missing = []
    if not isinstance(citations, list) or not citations:
        missing.append({"source_record_id": None, "reason": "no_citations"})
        return {"ok": False, "missing": missing}

    for citation in citations:
        if isinstance(citation, Citation):
            citation = citation.model_dump()
        if not isinstance(citation, dict):
            citation = {}
        key, raw = citation.get("source_record_id"), citation.get("quote")
        quote = _normalize(raw) if isinstance(raw, str) else ""
        if not isinstance(key, str) or not key.strip() or not isinstance(sources.get(key), str):
            reason = "missing_source"
        elif not quote:
            reason = "empty_quote"
        elif context and not _matches_context(key, quote, event_source_id, context, source_contexts):
            reason = "context_mismatch"
        elif not _contains(sources[key], quote):
            reason = "quote_not_found"
        else:
            continue
        missing.append({"source_record_id": key, "reason": reason})
    return {"ok": not missing, "missing": missing}


class CitationDecision(NamedTuple):
    """인용 검증 후의 처리 방향. 원문과 식별자는 반환하지 않는다."""

    action: Literal["continue", "retry", "ask", "hold"]
    reason: str


def classify_citation_failure(
    report: dict[str, Any], *,
    origin: Literal["small", "large", "code"],
    sources: dict[str, str],
    required_source_ids: set[str] | None,
    required: bool = True,
) -> CitationDecision:
    """검증 결과 한 건을 판정한다. retry는 상위 모델 1회 재시도 후보만 뜻한다.

    필수 원문 ID는 모델 인용과 독립적으로 현재 예약에서 정한다. 대상이 모호하면
    None을 준다. 필수 근거를 이미 확보한 뒤 검사하는 부가 인용만 required=False다.
    continue여도 검증에 실패한 인용과 초안은 계속 제외한다.
    """
    if report.get("ok") is True and report.get("missing") == []:
        return CitationDecision("continue", "verified")
    if not required:
        return CitationDecision("continue", "optional_excluded")

    failures = report.get("missing")
    if report.get("ok") is not False or not isinstance(failures, list) or not failures:
        return CitationDecision("hold", "invalid_report")
    if any(not isinstance(f, dict) or not isinstance(f.get("reason"), str) for f in failures):
        return CitationDecision("hold", "invalid_report")
    reasons = {f["reason"] for f in failures}
    if required_source_ids is None or "context_mismatch" in reasons:
        return CitationDecision("ask", "context_mismatch")
    # 다른 예약의 원문이나 공백뿐인 본문으로는 필수 근거를 채울 수 없다.
    if not required_source_ids or any(
        not key.strip() or not isinstance(sources.get(key), str) or not _normalize(sources[key])
        for key in required_source_ids
    ):
        return CitationDecision("ask", "missing_source")

    # 한 건에 오류가 여러 개여도 인용 순서에 따라 판정이 바뀌지 않는다.
    priority = ("missing_source", "no_citations", "empty_quote", "quote_not_found")
    if not reasons or reasons.difference(priority):
        return CitationDecision("hold", "invalid_report")
    reason = next(r for r in priority if r in reasons)
    if reason == "missing_source":
        reason = "wrong_source_id"
    return CitationDecision("retry" if origin == "small" else "hold", reason)


def _matches_context(
    key: str, quote: str, event_source_id: str | None,
    context: dict[str, str], source_contexts: dict[str, dict[str, str]] | None,
) -> bool:
    """변경 시각은 항공사에서, 예약번호는 해당 예약에 연결된 원문에서만 인용한다."""
    ref = re.search(r"예약\s*([A-Z]+-\d+)", quote)
    if key == event_source_id:
        return ref is None
    actual = (source_contexts or {}).get(key, {}).copy()
    if ref and event_source_id is not None:
        if actual.get("reservation_id") and actual["reservation_id"] != ref[1]:
            return False
        actual["reservation_id"] = ref[1]
    return all(value and actual.get(name) == value for name, value in context.items())


def rental_context(state: TripState, impact: Impact, item_id: str | None = None) -> dict[str, str]:
    """예약번호가 없는 여행에서는 다른 메일의 예약번호를 가져오지 않는다."""
    car = next((i for i in state.items if i.type == "rental" and i.id in impact.at_risk
                and (item_id is None or item_id == i.id)), None)
    if car is None:
        return {"trip_id": state.trip_id, "item": ""}
    context = {
        "trip_id": state.trip_id, "item": car.id, "reservation_id": getattr(car, "reservation_id", ""),
        "date": parse_aware(car.pickup_at).astimezone(ZoneInfo(state.tz)).date().isoformat(),
    }
    if getattr(car, "branch", None):
        context["branch"] = car.branch
    return context


def filter_drafts(
    drafts: list[Draft], sources: dict[str, str], *,
    context: dict[str, str] | None = None,
    source_contexts: dict[str, dict[str, str]] | None = None,
    impact: Impact | None = None,
    event_source_id: str | None = None,
) -> tuple[list[Draft], list[dict]]:
    """#7 생성 직후 호출한다. 반환된 초안만 표시하고 별도 검증 기록은 #21로 전달한다."""
    allowed, records = [], []
    for draft in drafts:
        result = verify_citations(draft, sources, context=context, source_contexts=source_contexts,
                                  event_source_id=event_source_id)
        if result["ok"]:
            allowed.append(draft)
        records.append({
            "kind": draft.kind, **result,
            "source_record_ids": [citation.source_record_id for citation in draft.citations],
            "calc_steps": list(impact.calc_steps) if impact and result["ok"] else [],
        })
    return allowed, records
