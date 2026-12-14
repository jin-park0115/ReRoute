import json
from pathlib import Path

import pytest

from reroute.knowledge.search import search_failure_knowledge


@pytest.fixture(scope="module")
def items():
    path = Path(__file__).resolve().parents[1] / "reroute" / "knowledge" / "failures.json"
    return json.loads(path.read_text(encoding="utf-8"))["items"]


@pytest.mark.parametrize(("query", "area", "first_id", "source_type"), [
    ("마감", "rental", "FK-RENTAL-CLOSE", "company"),
    ("렌터카 영업소 마감 시간", None, "FK-RENTAL-CLOSE", "company"),
    ("수하물", "flight", "FK-AIR-BAGGAGE", "team_rule"),
    ("체크인 마감", "hotel", "FK-HOTEL-LATE-ARRIVAL", "team_rule"),
    ("취소 위약금", "rental", "FK-RENTAL-CANCEL", "government"),
])
def test_best_match(query, area, first_id, source_type):
    first = search_failure_knowledge(query, area)[0]
    assert first["id"] == first_id
    assert first["source_type"] == source_type


def test_result_fields_and_evidence(items):
    fields = {"id", "area", "case", "condition", "exception", "check", "applies_to", "source"}
    for area in {item["area"] for item in items}:
        candidates = [item for item in items if item["area"] == area or area in item["applies_to"]]
        results = search_failure_knowledge("", area, top_k=len(items))
        assert len(results) == len(candidates)
        for result, item in zip(results, candidates):
            assert set(result) == fields | {"quote", "source_type", "score"}
            assert all(result[field] == item[field] for field in fields)
            assert result["quote"] == result["condition"] == item["condition"]
            assert result["source_type"] == item["source"]["type"]
            assert isinstance(result["score"], float)


def test_type_filter():
    results = search_failure_knowledge("마감", "hotel")
    assert results
    assert all(r["area"] == "hotel" or "hotel" in r["applies_to"] for r in results)


@pytest.mark.parametrize(("query", "area"), [
    ("마감", "unknown"), ("", None), ("  ", None), ("짐,.", "flight"), ("없는검색어", "hotel"),
])
def test_empty_results(query, area):
    assert search_failure_knowledge(query, area) == []


def test_empty_query_uses_catalog_order(items):
    expected = [i["id"] for i in items if i["area"] == "flight" or "flight" in i["applies_to"]]
    results = search_failure_knowledge(" \t", "flight")
    assert [r["id"] for r in results] == expected[:3]
    assert all(r["score"] == 0.0 for r in results)


def test_scores_and_tie_order():
    results = search_failure_knowledge("마감")
    assert [(r["id"], r["score"]) for r in results] == [
        ("FK-HOTEL-LATE-ARRIVAL", 6.0),
        ("FK-RENTAL-CLOSE", 4.0),
        ("FK-AIR-CHECKIN", 4.0),
    ]
    assert search_failure_knowledge("마감", top_k=1) == results[:1]
    assert search_failure_knowledge("체크인은,마감. 짐", "hotel")[0]["score"] == 9.0


def test_results_are_repeatable_and_independent():
    expected = search_failure_knowledge("수하물", "flight")
    results = search_failure_knowledge("수하물", "flight")
    assert results == expected
    results[0]["condition"] = ""
    results[0]["source"].clear()
    results[0]["applies_to"].clear()
    assert search_failure_knowledge("수하물", "flight") == expected
