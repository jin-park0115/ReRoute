from datetime import date

import pytest

from reroute.pipeline import indoor_fees


@pytest.mark.parametrize(
    "change",
    [
        {"ADULT_CHRGE": ""},
        {"ETC_CHRGE_INFO": "전시별 상이"},
        {"LATITUDE": "37"},
        {"REFERENCE_DATE": "2024-01-01"},
        {},
        None,
    ],
)
def test_fee_requires_unique_current_match(monkeypatch, change):
    record = {
        "LATITUDE": "33",
        "LONGITUDE": "126",
        "ADULT_CHRGE": "0",
        "REFERENCE_DATE": "2026-10-01",
        **(change or {}),
    }
    monkeypatch.setattr(
        indoor_fees,
        "_catalog",
        lambda day: {"박물관": [record] * (2 if change is None else 1)},
    )
    row = {
        "kind": "museum",
        "name": "박물관",
        "coords": {"latitude": 33, "longitude": 126},
        "price_krw": None,
    }
    indoor_fees.enrich([row], date(2026, 12, 1))
    assert row.get("admission") == (0 if change == {} else None)
    assert row["price_krw"] is None
