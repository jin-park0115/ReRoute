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

# 일반 규정이나 소요 시간에 관한 질문만 원문 그대로 검색한다.
_TOPICS = (
    (r"셔틀", r"대기|이동|어디|배차"),
    (r"영업소", r"인수|마감"),
    (r"수하물", r"출구"),
    (r"호텔|숙소", r"노쇼|위약금|마감.*넘기"),
    (r"대한항공", r"국내선.*(?:체크인|탑승)"),
    (r"따로|별도|분리", r"발권|연결 보호"),
    (r"지연|결항", r"통지|통보"),
    (r"렌터카|자동차대여업", r"예약금|공제"),
)


def is_knowledge_question(text: str) -> bool:
    t = text.strip()
    if not re.search(r"\?$|나요$|언제|얼마|몇\s*분|어디|어떻게\s*돼", t):
        return False
    if re.search(r"(?:^|\s)(?:내|제|우리|저희)(?:\s|가)|예약(?!금)|메일|오늘|지금|해\s*줘|해\s*주세요|[A-Z]{2}\d", t):
        return False
    return any(re.search(a, t) and re.search(b, t) for a, b in _TOPICS)
