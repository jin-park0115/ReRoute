import pytest

from reroute.knowledge.search import is_knowledge_question, search_failure_knowledge


@pytest.mark.parametrize(("query", "quote"), [
    ("셔틀 이동에 몇 분 걸리나요?", "5~15분"),
    ("수하물 찾고 출구까지 얼마나 걸려?", "20분"),
    ("호텔 노쇼 위약금이 있나요?", "위약금"),
    ("대한항공 국내선 탑승 마감은 언제야?", "10분"),
    ("따로 발권하면 연결 보호가 되나요?", "별개 계약"),
    ("지연 통지는 몇 분부터인가요?", "30분"),
    ("렌터카 취소 시 예약금은 어떻게 돼?", "전액"),
])
def test_general_query_preserves_evidence(query, quote):
    assert is_knowledge_question(query)
    assert quote in search_failure_knowledge(query)[0]["condition"]


@pytest.mark.parametrize("text", [
    "내 렌터카 예약금은 얼마야?", "예약 메일에 셔틀 이동 시간이 있어?",
    "위탁 수하물이 있어?", "호텔 노쇼 위약금 취소해줘", "셔틀 이동 시간 확인했어",
])
def test_no_general_lookup_for_personal_or_other_requests(text):
    assert not is_knowledge_question(text)
