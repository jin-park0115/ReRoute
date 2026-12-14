import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DATABASE = ROOT / "reroute" / "knowledge" / "failures.json"
AREAS = {"rental", "flight", "hotel"}
SCENARIO_IDS = {"FK-RENTAL-CLOSE", "FK-AIR-BAGGAGE", "FK-HOTEL-LATE-ARRIVAL"}


@pytest.fixture(scope="module")
def items():
    return json.loads(DATABASE.read_text(encoding="utf-8"))["items"]


def test_failure_catalog_coverage(items):
    assert isinstance(items, list)
    assert len(items) >= 8
    ids = {item["id"] for item in items}
    assert len(ids) == len(items)
    assert SCENARIO_IDS <= ids
    assert {item["area"] for item in items} == AREAS


def test_failure_fields(items):
    for item in items:
        for field in ("id", "area", "case", "condition", "exception", "check", "license"):
            value = item[field]
            assert isinstance(value, str) and value.strip(), (item.get("id"), field)

        applies_to = item["applies_to"]
        assert isinstance(applies_to, list) and applies_to, item["id"]
        assert set(applies_to) <= AREAS | {"appointment"}, item["id"]

        keywords = item["keywords"]
        assert isinstance(keywords, list) and 3 <= len(keywords) <= 6, item["id"]
        assert all(isinstance(word, str) and word.strip() for word in keywords), item["id"]


def test_failure_sources(items):
    for item in items:
        source = item["source"]
        for field in ("title", "url", "publisher", "type", "checked"):
            value = source[field]
            assert isinstance(value, str) and value.strip(), (item["id"], field)

        assert source["type"] in {"government", "company", "news", "team_rule"}, item["id"]
        if source["type"] == "team_rule":
            assert source["url"] == "sample-data/trip_state.json", item["id"]
            path = (ROOT / source["url"]).resolve()
            assert ROOT in path.parents and path.is_file(), item["id"]
        else:
            assert source["url"].startswith("https://"), item["id"]
