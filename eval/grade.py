"""임시 구현(#3): 채점하지 않음(None). 실제 구현: #26 희주."""

from typing import Any


def grade(scenario: dict[str, Any], log: list[dict[str, Any]]) -> dict[str, Any]:
    return {"correct": None, "false_alarm": None, "duplicate": None}
