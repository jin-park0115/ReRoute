"""실패 사례를 검색하고 조건 원문과 출처를 함께 반환한다."""

import json
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any


_TYPES = {"rental", "flight", "hotel", "appointment"}
_RESULT_FIELDS = ("id", "area", "case", "condition", "exception", "check", "applies_to", "source")


@lru_cache(maxsize=1)
def _load_items() -> list[dict[str, Any]]:
    with Path(__file__).with_name("failures.json").open(encoding="utf-8") as database:
        return json.load(database)["items"]


def _score(item: dict[str, Any], tokens: list[str]) -> float:
    score = 0.0
    for token in tokens:
        if any(token in keyword or keyword in token for keyword in item["keywords"]):
            score += 3
        score += sum(token in item[field] for field in ("case", "condition", "check"))
    return score


def search_failure_knowledge(
    query: str, type: str | None = None, top_k: int = 3
) -> list[dict[str, Any]]:
    if top_k <= 0 or (type is not None and type not in _TYPES):
        return []

    browse_by_type = not query.strip() and type is not None
    tokens = re.findall(r"\w{2,}", query)
    if not tokens and not browse_by_type:
        return []

    matches = []
    for item in _load_items():
        if type is not None and type != item["area"] and type not in item["applies_to"]:
            continue
        score = _score(item, tokens)
        if score or browse_by_type:
            matches.append((score, item))

    matches.sort(key=lambda match: match[0], reverse=True)
    results = []
    for score, item in matches[:top_k]:
        result = deepcopy({field: item[field] for field in _RESULT_FIELDS})
        result.update(source_type=item["source"]["type"], quote=item["condition"], score=score)
        results.append(result)
    return results
