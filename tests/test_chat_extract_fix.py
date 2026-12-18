import pytest

from reroute.agent.chat_extract_fix import checked_bag, delay_minutes


@pytest.mark.parametrize(("text", "expected"), [
    ("늦잠 자서 한 시간 늦을 것 같아", 60),
    ("길이 막혀서 1시간 20분 늦겠어", 80),
    ("저 5분 정도 지각할 것 같아요", 5),
    ("공항 가는 길인데 45분 늦을 듯", 45),
    ("나 반 시간 늦어", 30),
    ("두 시간 반 지각", 150),
    ("나 지각했어", None),
])
def test_delay_minutes(text, expected):
    assert delay_minutes(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("위탁 수하물 있어요", True),
    ("부치는 짐은 없어요", False),
    ("맡길 짐 하나 있어", True),
    ("기내 가방만 있고 위탁 수하물은 없어", False),
    ("캐리어를 부칠 거야", True),
    ("짐을 부칠 거 아니야", False),
    ("캐리어를 맡길 거 같기도 해", None),
    ("수하물 위탁 안 해요", False),
    ("위탁 수하물 찾고 출구까지 몇 분 잡아야 해?", None),
    ("캐리어를 부칠 거면 얼마예요?", None),
    ("수하물 있으면 어떻게 해", None),
    ("기내 가방만 있어", None),
])
def test_checked_bag(text, expected):
    assert checked_bag(text) is expected
