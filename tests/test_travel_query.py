import pytest

from reroute.agent.travel_query import parse


@pytest.mark.parametrize(("text", "expected"), [
    ("두 번째 걸로 해줘", 2), ("그럼 2번으로", 2), ("첫 번째", 1), ("4번", 4),
    ("이동 대안 보여줘", "list"), ("다른 이동 수단은?", "list"), ("추천 이동편 알려줘", "list"),
    ("더 싼 건 없어?", "cheaper"), ("그것보다 저렴한 거", "cheaper"),
    ("아까 말한 것보다 싼 건 없어?", "cheaper"),
    ("두 번째 말고", "clarify"), ("2번이 더 싸면 해줘", "clarify"),
    ("1번 또는 2번", "clarify"), ("0번", "clarify"),
    ("환승 2번까지", None), ("예산 2만원으로", None), ("두 번째 일정 취소해줘", None),
    ("더 싼 항공편 없어?", None), ("택시로 해줘", None), ("2번 버스", None), ("안녕", None),
])
def test_parse(text, expected):
    assert parse(text) == expected
