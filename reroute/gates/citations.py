"""임시 구현(#3): 항상 통과. 실제 구현: #19 상재."""

from typing import Any


def verify_citations(draft: dict[str, Any], sources: dict[str, str]) -> dict[str, Any]:
    return {"ok": True, "missing": []}
