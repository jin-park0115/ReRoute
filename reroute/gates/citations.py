"""검증된 원문만 초안에 연결한다. 계산 근거는 원문 인용과 분리한다."""

import re
import unicodedata
from collections import Counter
from typing import Any, Literal, NamedTuple
from zoneinfo import ZoneInfo

from reroute.tools.timeutil import parse_aware
from reroute.types import Citation, DecisionKind, Draft, Event, Impact, TripState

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
    """실행 기록에는 동작과 사유만 남긴다. 재시도의 원문 ID는 별도로 전달한다."""

    action: Literal["continue", "retry", "ask", "hold"]
    reason: str

    def to_dict(self) -> dict[str, str]:
        return self._asdict()


_PRIORITY = ("context_mismatch", "missing_source", "no_citations", "empty_quote", "quote_not_found")


def classify_citation_failure(
    report: dict[str, Any], *,
    origin: Literal["small", "large", "code"],
    sources: dict[str, str],
    required_source_ids: set[str] | None,
    source_record_ids: list[str] | None = None,
    required: bool = True,
) -> CitationDecision:
    """제출한 인용 ID(중복 포함)에서 검증에 실패한 개수만큼 빼고 필수 근거를 대조한다."""
    failures = report.get("missing")
    ok = report.get("ok")
    if (not isinstance(failures, list) or not isinstance(ok, bool) or ok == bool(failures)
            or any(not isinstance(f, dict) or f.get("reason") not in _PRIORITY
                   or not isinstance(f.get("source_record_id"), (str, type(None))) for f in failures)):
        return CitationDecision("hold", "invalid_report")
    reasons = {f["reason"] for f in failures}
    if origin == "code" and failures:
        return CitationDecision("hold", next(r for r in _PRIORITY if r in reasons))
    if not required:
        return CitationDecision("continue", "optional_excluded" if failures else "verified")
    unavailable = "ask" if origin == "small" else "hold"
    if required_source_ids is None:
        return CitationDecision(unavailable, "context_mismatch")
    if not required_source_ids or any(
        not isinstance(key, str) or not key.strip() or not isinstance(sources.get(key), str) or not _normalize(sources[key])
        for key in required_source_ids
    ):
        return CitationDecision(unavailable, "missing_source")

    ids = source_record_ids if source_record_ids is not None else report.get("source_record_ids")
    if ids is None and not failures:
        # verify_citations의 ok만으로는 무엇을 인용했는지 알 수 없다.
        return CitationDecision("hold", "invalid_report")
    valid = Counter(ids or [])
    valid.subtract(f["source_record_id"] for f in failures if isinstance(f.get("source_record_id"), str))
    uncovered = {key for key in required_source_ids if valid[key] < 1}
    if not uncovered:
        return CitationDecision("continue", "optional_excluded" if failures else "verified")
    if "context_mismatch" in reasons:
        return CitationDecision(unavailable, "context_mismatch")

    # 선택 인용의 오류가 필수 인용의 실제 실패 사유를 덮지 않게 한다.
    relevant = {f["reason"] for f in failures if f.get("source_record_id") in uncovered}
    if not relevant and not (set(ids or []) & sources.keys()):
        relevant = reasons & {"missing_source", "no_citations"}
    reason = next((r for r in _PRIORITY if r in relevant), "required_not_cited")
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


def _booking_metadata(actual: dict, source: str) -> dict:
    """예약번호가 메타데이터에 없는 예전 메일은 본문에서 단일 번호만 인정한다."""
    refs = set(re.findall(r"예약\s*([A-Z]+-\d+)", _normalize(source)))
    if not refs:
        return actual
    if len(refs) != 1 or (actual.get("reservation_id") and actual["reservation_id"] not in refs):
        return {}
    return {**actual, "reservation_id": next(iter(refs))}


def required_source_ids(
    event: Event, state: TripState, impact: Impact, *,
    sources: dict[str, str], source_contexts: dict[str, dict], decision: DecisionKind,
) -> set[str] | None:
    """개입 시 알림과 현재 위험 예약에 연결된 원문만 요구한다. None은 대상이 모호한 경우다."""
    if decision != "intervene":
        return set()
    if event.trip_id != state.trip_id:
        return None
    keys = {event.source_record_id}
    for car in state.items:
        if car.type != "rental" or car.id not in impact.at_risk:
            continue
        expected = rental_context(state, impact, car.id)
        candidates = []
        for key, actual in source_contexts.items():
            if (key == event.source_record_id or actual.get("trip_id") != state.trip_id
                    or actual.get("item") != car.id):
                continue
            context = _booking_metadata(actual, sources.get(key) or "")
            if all(value and context.get(k) == value for k, value in expected.items()):
                candidates.append(key)
        if len(candidates) > 1:
            return None
        keys.update(candidates)
    return keys


class ModelCitationCheck(NamedTuple):
    """판정만 기록한다. verified는 표시용, retry_errors는 다음 모델에만 전달한다."""

    decision: CitationDecision
    verified: list[Citation]
    retry_errors: list[dict[str, str]]


def check_model_citations(
    citations: list[Citation], *, decision: DecisionKind, origin: Literal["small", "large"],
    event: Event, state: TripState, impact: Impact, sources: dict[str, str], source_contexts: dict[str, dict],
) -> ModelCitationCheck:
    """모델이 낸 인용을 묶어서 판정한다. 후보별로 다른 예약의 문맥을 적용한다."""
    required = required_source_ids(event, state, impact, decision=decision,
                                   sources=sources, source_contexts=source_contexts)
    allowed = required if required is not None else set()
    if decision != "intervene" and event.trip_id == state.trip_id:
        allowed = {event.source_record_id}
    verified, failures = [], []
    for cite in citations:
        key = cite.source_record_id
        if key not in allowed:
            reason = "context_mismatch" if key in sources or key in source_contexts else "missing_source"
            failures.append({"source_record_id": key, "reason": reason})
            continue
        context = {"trip_id": state.trip_id}
        metadata = {}
        if key != event.source_record_id:
            context = rental_context(state, impact, source_contexts[key]["item"])
            metadata[key] = _booking_metadata(source_contexts[key], sources.get(key) or "")
        # 위에서 원문 소속을 확인했다. 여기서는 인용 문구가 다른 예약을 가리키는지도 확인한다.
        report = verify_citations({"citations": [cite]}, sources, event_source_id=event.source_record_id,
                                  context=context, source_contexts=metadata)
        if report["ok"]:
            verified.append(cite)
        failures.extend(report["missing"])
    if not citations:
        failures.append({"source_record_id": None, "reason": "no_citations"})
    result = classify_citation_failure(
        {"ok": not failures, "missing": failures}, origin=origin, sources=sources,
        required_source_ids=required, required=decision == "intervene",
        source_record_ids=[c.source_record_id for c in citations],
    )
    retry_errors = []
    if result.action == "retry":
        for key in sorted(allowed - {c.source_record_id for c in verified}):
            reasons = {f["reason"] for f in failures if f["source_record_id"] == key}
            reason = next((r for r in _PRIORITY if r in reasons), "required_not_cited")
            if result.reason in ("no_citations", "wrong_source_id"):
                reason = result.reason
            retry_errors.append({"source_record_id": key, "reason": reason})
    return ModelCitationCheck(result, verified if result.action == "continue" else [], retry_errors)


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
