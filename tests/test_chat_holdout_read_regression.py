"""Read-only interpretation must never generate approval or unrelated citations."""
import pytest

from eval.chat_routing import NOW, _states
from reroute.agent import chat


@pytest.mark.parametrize("text,item", [
    ("해솔 스테이 쪽은 예약대로 잡혀 있나?", "HTL-1"),
    ("숙소는 변경됨으로 표시돼 있어?", "HTL-1"),
    ("렌터카 쪽은 업체 확정까지 난 거야?", "CAR-1"),
    ("친구와 저녁 약속은 변경됨으로 나와?", "APT-1"),
    ("바른렌터카 제주공항점 예약은 아직 살아 있어?", "CAR-1"),
])
def test_status_paraphrases(text, item):
    state = _states()["taxi"]
    out = chat.reply(text, state, None, NOW)
    assert out["intent"]["kind"] == "status"
    assert out["intent"]["item_id"] == item
    assert out["card"] is None and out["action"] is None


@pytest.mark.parametrize("text", [
    "제주 여행 끝나고 읽을 추리소설 추천해 줘",
    "회사 면접에서 자기소개는 어떻게 하면 좋을까?",
    "집에서 키울 만한 실내 식물 추천해 줘",
    "운동화 세탁할 때 주의할 점은?",
    "엑셀에서 중복 셀 찾는 방법 알려줘",
])
def test_unrelated_requests_have_no_travel_citations_or_cards(text):
    state = _states()["taxi"]
    out = chat.reply(text, state, None, NOW)
    assert out["intent"]["kind"] == "out_of_scope"
    assert not out.get("citations")
    assert out["card"] is None and out["action"] is None


@pytest.mark.parametrize("text", [
    "렌터카 예약 취소 위약금 기준을 찾아봐 줘",
    "대한항공 국내선 체크인 마감 규정 알려줘",
])
def test_general_knowledge_is_read_only(text):
    state = _states()["taxi"]
    out = chat.reply(text, state, None, NOW)
    assert out["intent"]["kind"] == "ask"
    assert out["card"] is None and out["action"] is None


@pytest.mark.parametrize("text", ["내일 독서 추가할 생각은 아직 없어", "시간 되면 독서 추가해줘"])
def test_negative_or_conditional_add_has_no_card(text):
    state = _states()["taxi"]
    out = chat.reply(text, state, None, NOW)
    assert out["intent"]["kind"] == "unclear"
    assert out["card"] is None and out["action"] is None

@pytest.mark.parametrize(("text", "item"), [
    ("아까 택시 제안 때문에 차 예약도 바뀌었어?", "CAR-1"),
    ("친구 만나는 일정 그대로야?", "APT-1"),
])
def test_status_change_questions(text, item):
    out = chat.reply(text, _states()["taxi"], None, NOW)
    assert out["intent"]["kind"] == "status"
    assert out["intent"]["item_id"] == item
    assert out["card"] is None


@pytest.mark.parametrize(("text", "alternative"), [
    ("버스 말고 택시로 갈게", "ALT-TAXI"),
    ("택시 대신 리무진 버스 선택할래", "ALT-LIMO"),
])
def test_explicit_transport_selection(text, alternative):
    state = _states()["taxi"]
    intent = chat.by_rules(text, state, NOW)
    assert intent.kind == "approve"
    assert intent.alternative_id == alternative
