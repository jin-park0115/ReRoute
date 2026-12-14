"""임시 구현(#3): 고정 1건. 실제 구현: #23 DB·#24 검색 희주."""

from typing import Any


def search_failure_knowledge(query: str, type: str | None = None) -> list[dict[str, Any]]:
    return [{
        "id": "FK-RENTAL-CLOSE",
        "condition": "렌터카 지점은 마감 시각 이후 픽업 불가",
        "exception": "공항 안 24시간 지점",
        "source": "임시 고정값(#23에서 출처 확정)",
    }]
