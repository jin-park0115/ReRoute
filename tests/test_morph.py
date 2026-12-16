"""Kiwi 형태소 층(#119). Kiwi가 설치돼 있을 때만 돈다(CI test-kiwi 작업). 없을 때의 정규식 규칙은 다른 테스트가 본다."""

import pytest

pytest.importorskip("kiwipiepy")

from test_schedule_table import _msg, _state

from reroute.gates import channel_filter, morph, utterance

pytestmark = pytest.mark.skipif(not morph.available(), reason="REROUTE_NO_KIWI=1")


@pytest.mark.parametrize("text, after", [
    ("저녁 약속은 8시로 하자 난 10시에 자러 갈게", "05-24 20:00"),   # 뒤 절의 10시는 다른 이야기
    ("버스 20분 늦어 저녁 약속 8시로 미루자", "05-24 20:00"),        # 앞 절은 사유
    ("저녁 약속 8시로 하자 내일은 비 온대", "05-24 20:00"),          # 뒤 절의 내일은 날씨 이야기
])
def test_unpunctuated_clauses_are_read_apart(text, after):
    d = channel_filter.handle(_msg(text), _state())
    assert d.decision == "change_confirmed" and d.schedule_change.after.strftime("%m-%d %H:%M") == after


@pytest.mark.parametrize("text", ["저녁 약속 땡기자 6시로", "내일 박물관 오전으로 당기자 11시 어때", "저녁 8시에 보자 아니 9시에 보자",
                                  "저녁 약속 미루자 엄마 입원하셨어", "저녁 8시로 미루자고 해 볼게"])
def test_tails_without_their_own_clause_stay_attached(text):
    assert len(utterance.sentences(text)) == 1


@pytest.mark.parametrize("text, word", [
    ("저녁 약속 취소 안함", "취소"), ("8시로 확정은 안됨", "확정"), ("8시로 확정까진 아님", "확정"),
    ("약속 취소 못 해", "취소"), ("취소까진 안 해도 돼", "취소"), ("미루진 말고", "미루"),
])
def test_negation_forms_regex_misses(text, word):
    at = text.index(word)
    assert morph.negated(text, at, at + len(word)) is True


@pytest.mark.parametrize("text, word", [("저녁 약속 취소하자 안 될 것 같아", "취소"), ("보자 아니 9시에", "보자")])
def test_negation_stops_at_clause_end_and_correction(text, word):
    at = text.index(word)
    assert morph.negated(text, at, at + len(word)) is False


def test_long_text_falls_back_to_regex():
    assert morph.tokens("가" * (morph.MAX_LEN + 1)) is None
